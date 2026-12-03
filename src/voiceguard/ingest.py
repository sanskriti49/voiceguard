import csv
import hashlib
import io
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from .models import MAX_EVENTS, Call, DeadLetter, Event

MAX_BYTES = 32 * 1024 * 1024
MAX_RECORDS = 50_000
MAX_LINE = 4 * 1024 * 1024
EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)
CALL_ALIASES = {
    "call_id": ("conversation_id", "callId"),
    "events": ("turns", "messages"),
    "timezone": ("tz",),
    "agent_id": ("agentId",),
    "started_at": ("start_time",),
}
EVENT_ALIASES = {
    "event_id": ("turn_id", "id"),
    "sequence": ("seq", "turn_index"),
    "timestamp": ("time", "ts"),
    "role": ("speaker",),
    "text": ("transcript", "utterance", "content"),
}
CALL_FIELDS = set(Call.model_fields) - {"events"}


def canonical(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def decode(raw: str) -> Any:
    def reject_constant(_: str) -> None:
        raise ValueError("invalid JSON constant")

    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)


def aliases(value: object, mapping: dict[str, tuple[str, ...]]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("expected object")
    result = value.copy()
    for key, options in mapping.items():
        for option in options:
            if option in result:
                alias_value = result.pop(option)
                if key in result and canonical(result[key]) != canonical(alias_value):
                    raise ValueError("conflicting alias")
                result[key] = alias_value
    return result


def event_from(value: object) -> tuple[Event, bool]:
    row = aliases(value, EVENT_ALIASES)
    if "kind" not in row:
        row["kind"] = "turn" if "role" in row else "tool" if "name" in row else None
    if isinstance(row.get("role"), str):
        role = row["role"].strip().lower()
        row["role"] = {
            "assistant": "agent",
            "bot": "agent",
            "user": "customer",
            "caller": "customer",
        }.get(role, role)
    event = EVENT_ADAPTER.validate_json(canonical(row))
    if event.timestamp:
        event.timestamp = event.timestamp.astimezone(UTC)
    unpositioned = event.event_id is None and event.sequence is None and event.timestamp is None
    if event.event_id is None:
        body = event.model_dump(mode="json", exclude={"event_id"})
        if body.get("audio") is None:
            body.pop("audio", None)
        event.event_id = digest(body)
    return event, unpositioned


@dataclass
class CallInput:
    ref: str
    call: Call
    ordered: bool
    issues: tuple[str, ...]


@dataclass
class Batch:
    source: str = "unavailable"
    calls: list[CallInput] = field(default_factory=list)
    dead_letters: list[DeadLetter] = field(default_factory=list)


@dataclass
class Collected:
    ref: str
    metadata: dict[str, Any]
    events: dict[str, Event] = field(default_factory=dict)
    conflicts: set[str] = field(default_factory=set)
    metadata_conflicts: set[str] = field(default_factory=set)
    issues: set[str] = field(default_factory=set)

    def add(self, value: object) -> None:
        try:
            event, unpositioned = event_from(value)
        except (ValueError, TypeError, RecursionError, OverflowError):
            self.issues.add("invalid_event")
            return
        assert event.event_id is not None
        key = event.event_id
        if key in self.conflicts:
            return
        if key in self.events and self.events[key] != event:
            del self.events[key]
            self.conflicts.add(key)
            self.issues.add("conflicting_duplicate")
            return
        if key in self.events and unpositioned:
            self.issues.add("ambiguous_anonymous_retransmission")
            return
        if key not in self.events and len(self.events) + len(self.conflicts) >= MAX_EVENTS:
            self.issues.add("event_limit")
            return
        self.events[key] = event

    def build(self) -> CallInput:
        events = list(self.events.values())
        sequences = [event.sequence for event in events]
        times = [event.timestamp for event in events]
        ordered = False
        if None not in sequences and len(set(sequences)) == len(events):
            events.sort(key=lambda event: event.sequence or 0)
            known_times = [event.timestamp for event in events if event.timestamp is not None]
            ordered = known_times == sorted(known_times)
            if not ordered:
                self.issues.add("conflicting_time_order")
        elif any(sequence is not None for sequence in sequences):
            # A duplicate or partial sequence can be replaced by a complete independent clock.
            ordered = None not in times and len(set(times)) == len(events)
        elif None not in times:
            ordered = len(set(times)) == len(events)
        if ordered and not (None not in sequences and len(set(sequences)) == len(events)):
            events.sort(key=lambda event: event.timestamp or datetime.min.replace(tzinfo=UTC))
        if not ordered:
            events.sort(key=lambda event: event.event_id or "")
            self.issues.add("ambiguous_event_order")
        raw = self.metadata | {"events": [event.model_dump(mode="json") for event in events]}
        try:
            call = Call.model_validate_json(canonical(raw))
        except ValidationError:
            # Preserve valid events when envelope/account metadata fails validation.
            call = Call(call_id=self.metadata["call_id"], events=events)
            self.issues.add("invalid_call_metadata")
        return CallInput(self.ref, call, ordered, tuple(sorted(self.issues)))


def csv_rows(raw: str) -> list[object]:
    reader = csv.DictReader(io.StringIO(raw), strict=True)
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)) or not headers:
        raise ValueError("invalid CSV header")
    rows: list[object] = []
    json_fields = {
        "account",
        "events",
        "turns",
        "messages",
        "arguments",
        "audio",
        "granted",
        "complete",
        "authority_complete",
        "max_amount_paise",
        "sequence",
        "seq",
        "turn_index",
    }
    for row in reader:
        if len(rows) >= MAX_RECORDS:
            raise ValueError("record limit")
        try:
            if None in row:
                raise ValueError("extra CSV columns")
            rows.append(
                {
                    key: decode(value) if key in json_fields else value
                    for key, value in row.items()
                    if value not in ("", None)
                }
            )
        except (ValueError, RecursionError):
            rows.append(None)
    return rows


def load(path: Path) -> Batch:
    try:
        with path.open("rb") as stream:
            return load_bytes(stream.read(MAX_BYTES + 1), path.suffix.lower())
    except OSError:
        return Batch(dead_letters=[DeadLetter(record=0, code="invalid_input")])


def load_bytes(contents: bytes, extension: str) -> Batch:
    batch = Batch()
    try:
        if len(contents) > MAX_BYTES:
            raise ValueError("file limit")
        batch.source = extension + ":" + hashlib.sha256(contents).hexdigest()
        raw = contents.decode("utf-8-sig")
        if extension == ".jsonl":
            records: list[object] = []
            for line in io.StringIO(raw):
                if len(records) >= MAX_RECORDS:
                    raise ValueError("record limit")
                try:
                    records.append(decode(line) if len(line) <= MAX_LINE else None)
                except (ValueError, RecursionError):
                    records.append(None)
        elif extension == ".json":
            parsed = decode(raw)
            if isinstance(parsed, dict) and set(parsed) == {"calls"}:
                parsed = parsed["calls"]
            records = parsed if isinstance(parsed, list) else [parsed]
        elif extension == ".csv":
            records = csv_rows(raw)
        else:
            raise ValueError("unsupported input")
        if not records or len(records) > MAX_RECORDS:
            raise ValueError("record count")
    except (OSError, ValueError, csv.Error, RecursionError):
        batch.dead_letters.append(DeadLetter(record=0, code="invalid_input"))
        return batch

    groups: dict[str, Collected] = {}
    record_ids: dict[str, list[int]] = defaultdict(list)
    for index, record in enumerate(records, 1):
        group = None
        try:
            row = aliases(record, CALL_ALIASES)
            call_id = row.get("call_id")
            if not isinstance(call_id, str) or not 0 < len(call_id) <= 128:
                raise ValueError("invalid call id")
            if call_id not in groups:
                groups[call_id] = Collected(f"call-{len(groups) + 1}", {"call_id": call_id})
            group = groups[call_id]
            record_ids[call_id].append(index)
            values = row.pop("events", None) if "events" in row else [row]
            if not isinstance(values, list) or not values:
                raise ValueError("invalid events")
            for key in CALL_FIELDS & row.keys():
                if key in group.metadata_conflicts:
                    continue
                value = row[key]
                if key in group.metadata and canonical(group.metadata[key]) != canonical(value):
                    group.issues.add("conflicting_call_metadata")
                    group.metadata_conflicts.add(key)
                    del group.metadata[key]
                else:
                    group.metadata[key] = value
            if values[0] is row:
                values = [{key: value for key, value in row.items() if key not in CALL_FIELDS}]
            elif row.keys() - CALL_FIELDS:
                group.issues.add("unexpected_call_fields")
            if len(values) > MAX_EVENTS:
                group.issues.add("event_limit")
            for value in values[: MAX_EVENTS + 1]:
                group.add(value)
        except (ValueError, TypeError, RecursionError):
            if group:
                group.issues.add("invalid_record")
            else:
                batch.dead_letters.append(DeadLetter(record=index, code="invalid_record"))

    for call_id, group in groups.items():
        issues = set(group.issues)
        if group.events:
            batch.calls.append(group.build())
        if "invalid_call_metadata" in group.issues:
            issues.add("invalid_call_metadata")
        for issue in sorted(issues):
            batch.dead_letters.append(
                DeadLetter(record=record_ids[call_id][0], code=issue, call_ref=group.ref)
            )
    return batch
