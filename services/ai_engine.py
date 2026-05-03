import re
import json

from openai import RateLimitError, AuthenticationError, APIConnectionError
from fastapi import HTTPException

from config.ai_keys import get_ai_client
from services.Prompt_system import (
    CLASSIFICATION_SYSTEM_PROMPT,
    DECISION_SYSTEM_PROMPT,
    FOLLOWUP_SYSTEM_PROMPT,
    CHAT_SYSTEM_PROMPT,
)


def run_prompt(
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.2,
    parse_json: bool = False,
):
    """
    Send a prompt to the active AI provider and return the response.
    If parse_json=True the response is parsed and returned as a dict.
    """
    client, model = get_ai_client()

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
        )
    except AuthenticationError:
        raise HTTPException(status_code=401, detail="Invalid API key.")
    except RateLimitError:
        raise HTTPException(status_code=429, detail="Quota exceeded or rate limit hit. Check your plan and billing.")
    except APIConnectionError:
        raise HTTPException(status_code=503, detail="Could not connect to AI provider. Check your network.")

    content = response.choices[0].message.content.strip()

    if parse_json:
        # Strip markdown code fences that some models add around JSON
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
        return json.loads(content)

    return content


def classify_email(email_body: str) -> dict:
    """Classify an email and return a structured category dict."""
    user_prompt = f"Analyze the following email:\n\n{email_body}"
    return run_prompt(CLASSIFICATION_SYSTEM_PROMPT, user_prompt, parse_json=True)


def decide_next_action(context: str) -> dict:
    """Decide what action to take given the full thread context."""
    user_prompt = f"Analyze this conversation:\n\n{context}"
    return run_prompt(DECISION_SYSTEM_PROMPT, user_prompt, parse_json=True)


def generate_followup(context: str) -> str:
    """Generate a professional follow-up email body for the thread."""
    user_prompt = (
        f"Conversation context:\n{context}\n\n"
        "Generate a follow-up email body asking for a status update. "
        "Do NOT include a Subject line or any headers."
    )
    text = run_prompt(FOLLOWUP_SYSTEM_PROMPT, user_prompt, temperature=0.4)
    # Belt-and-suspenders: strip any "Subject: ..." line the model may have hallucinated
    text = re.sub(r"(?im)^subject\s*:[^\n]*\n?", "", text).lstrip()
    return text


def chat_about_thread(context: str, user_message: str) -> str:
    """Answer a user question, optionally grounded in a thread's context."""
    if context:
        user_prompt = (
            f"Email thread context:\n\n{context}\n\n"
            f"---\n\nUser question: {user_message}"
        )
    else:
        user_prompt = user_message
    return run_prompt(CHAT_SYSTEM_PROMPT, user_prompt, temperature=0.5)