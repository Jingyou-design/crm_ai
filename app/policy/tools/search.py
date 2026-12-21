import unicodedata


def normalize_search_text(value: str) -> str:
    return "".join(
        character.casefold()
        for character in value
        if not character.isspace()
        and unicodedata.category(character)[0] not in {"P", "S", "Z"}
    )


def build_search_terms(query: str | None) -> list[str]:
    if not query or not (normalized := normalize_search_text(query)):
        return []

    chunks: list[str] = []
    current: list[str] = []
    for character in query.strip():
        if character.isspace() or unicodedata.category(character)[0] in {"P", "S", "Z"}:
            if current:
                chunks.append("".join(current))
                current = []
        else:
            current.append(character)
    if current:
        chunks.append("".join(current))

    return list(dict.fromkeys([normalized, *(normalize_search_text(item) for item in chunks)]))


__all__ = ["build_search_terms", "normalize_search_text"]
