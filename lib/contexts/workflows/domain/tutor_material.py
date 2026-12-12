"""An exercise includes its image. The identical material follows all roles and saved examples."""


def material(text, image=None):
    if image is None:
        return text
    return [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": image}}]


def unpack(content):
    if isinstance(content, str):
        return content, None
    if (isinstance(content, list) and len(content) == 2 and all(isinstance(p, dict) for p in content)
            and content[0].get("type") == "text" and isinstance(content[0].get("text"), str)
            and content[1].get("type") == "image_url" and isinstance(content[1].get("image_url"), dict)):
        url = content[1]["image_url"].get("url")
        if isinstance(url, str) and url.startswith(("data:image/png;base64,", "data:image/jpeg;base64,")):
            return content[0]["text"], url
    raise ValueError("Expected text or one embedded exercise image")


def attach_exercise(messages, image):
    """Keep demonstrations, reviewer feedback and tool results separate from the current exercise."""
    if image is None:
        return messages
    for i in reversed(range(len(messages))):
        turn = messages[i]
        if turn["role"] == "user" and not turn.get("name"):
            if not isinstance(turn["content"], str):
                raise ValueError("Expected a distinct current exercise")
            return [*messages[:i], dict(turn, content=material(turn["content"], image)), *messages[i + 1:]]
    raise ValueError("Missing exercise for image")
