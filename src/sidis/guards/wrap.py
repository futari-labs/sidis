from sidis.llm import Message


def wrap_student_message(text: str, max_chars: int) -> str:
    """The student's text as data: capped, with every angle bracket escaped, inside one tag.

    Escaping stops the text from closing the wrapper or opening a tag of its own.
    """
    body = text[:max_chars].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"<student_message>\n{body}\n</student_message>"


def data_messages(system_prompt: str, wrapped_student_message: str) -> tuple[Message, ...]:
    """The only shape of a model prompt that carries student text: it sits in a user message."""
    return (
        Message(role="system", content=system_prompt),
        Message(role="user", content=wrapped_student_message),
    )
