from app.analysis.api.schema import IpApplicationPlan


def merge_application_plans(rows: list[IpApplicationPlan]) -> list[IpApplicationPlan]:
    groups = {}
    for row in rows:
        groups.setdefault((row.year, row.category), []).append(row)

    result = []
    for group in groups.values():
        first = group[0]
        if len(group) == 1:
            result.append(first)
            continue

        entries = dict.fromkeys(
            ((row.direction or "").strip(), row.application_count) for row in group
        )
        if len(entries) == 1:
            direction, count = next(iter(entries))
        else:
            # Different proposals may overlap. Keep each estimate with its direction.
            direction = "\n".join(
                f"{text}（建议 {amount} 件）" if amount is not None else text
                for text, amount in entries
                if text or amount is not None
            )
            count = None
        result.append(
            first.model_copy(
                update={
                    "direction": direction or None,
                    "application_count": count,
                    "source_ids": list(
                        dict.fromkeys(ref for row in group for ref in row.source_ids)
                    ),
                },
            )
        )
    return result
