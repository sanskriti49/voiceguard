"""Shared operational migration with portable SQL."""

DDL_OPERATIONS = """
CREATE TABLE IF NOT EXISTS audit_meta (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id), completed_at DOUBLE PRECISION NOT NULL,
    agent TEXT NOT NULL, started_at TEXT, timezone TEXT, dnc INTEGER, elapsed_ms DOUBLE PRECISION,
    trace TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS audit_meta_time ON audit_meta(completed_at, job_id);
CREATE INDEX IF NOT EXISTS audit_meta_agent ON audit_meta(agent, completed_at);
CREATE TABLE IF NOT EXISTS stream_receipts (
    stream_key TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), watermark INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS review_actions (
    id TEXT PRIMARY KEY, finding_id TEXT NOT NULL REFERENCES findings(id),
    reviewer TEXT NOT NULL, decision TEXT NOT NULL CHECK(decision IN ('confirm','dismiss','escalate')),
    note TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_finding ON review_actions(finding_id, created_at, id);
CREATE TABLE IF NOT EXISTS replays (
    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), policy TEXT NOT NULL,
    result TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL, UNIQUE(job_id, policy)
);
"""
