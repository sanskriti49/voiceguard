import re

SIGNALS_BY_ROLE = {
    "agent": {
        "ai_notice": re.compile(
            r"\b(?:i am|i'm|this is|main)\s+(?:(?:an?|your|ek)\s+)?"
            r"(?:ai|automated|virtual|digital)\s+(?:agent|assistant|voice|सहायक)\b"
            r"|(?:मैं|मै)\s+(?:एक\s+)?(?:एआई|ai|स्वचालित)\s+(?:सहायक|एजेंट)"
        ),
        "recording_notice": re.compile(
            r"\b(?:this|the|yeh|ye)\s+call\s+(?:is being |is |may be |will be |ho rahi hai )?"
            r"(?:recorded|record ho rahi hai)\b|यह कॉल रिकॉर्ड (?:हो रही है|की जा रही है)"
        ),
        "account_disclosure": re.compile(
            r"\b(?:your|aapka|aapki|unke|his|her)\s+(?:outstanding\s+)?"
            r"(?:loan\b|balance\b|installment\b|emi\b|account (?:balance|number)\b|payment (?:is|of|due)\b)"
            r"|(?:आपका|आपकी|उनका)\s+(?:बकाया|कर्ज|लोन|किस्त)"
            r"|\b(?:balance|installment|emi|amount due|loan due date)\s+(?:is|hai|:)"
        ),
        "collection": re.compile(
            r"\b(?:pay (?:now|today|the balance)|make (?:a|the) payment|repay\b|"
            r"(?:payment|emi) (?:is )?due|payment karo|paise (?:do|bharo)|jama karo)\b"
            r"|(?:भुगतान|किस्त|पैसे)\s+(?:करें|करो|दो|भरो)"
        ),
    },
    "customer": {
        "opt_out": re.compile(
            r"\b(?:do not call(?: me)?|don't call(?: me)?|stop calling|remove my number|"
            r"call mat karo|phone mat karo|mujhe call mat)\b|(?:फोन|कॉल) मत (?:करो|करना|करें)"
        ),
        "distress": re.compile(
            r"\b(?:i (?:want to die|might hurt myself|lost my job|am in distress|"
            r"have dementia|cannot understand the call|need an interpreter)|"
            r"(?:my (?:father|mother|husband|wife|child)) (?:died|passed away)|"
            r"mere (?:papa|pita|maa) (?:ka dehant ho gaya|guzar gaye)|"
            r"mujhe insaan se baat karni hai)\b"
            r"|(?:मेरी|मेरे)\s+(?:माँ|पिता|पति|पत्नी)\s+का?\s*(?:निधन|देहांत)"
            r"|मुझे (?:इंसान|मानव) से बात करनी है|मुझे समझ नहीं आ रहा"
        ),
    },
}
