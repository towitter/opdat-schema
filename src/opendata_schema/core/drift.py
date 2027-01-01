"""Stage (ii) continued: classify the differences between two structures.

| change                                                                 | severity |
| ---------------------------------------------------------------------- | -------- |
| field removed; type change (except integer→number); CRS change;        | breaking |
| geometry family change between defined families                        |          |
| required→nullable; type X→null; enum value removed; row count ±50 %;   | warning  |
| geometry family none↔defined; CRS known→unknown                        |          |
| field added; nullable→required; integer→number; type null→X;           | info     |
| description change; new enum value; role change; field order change    |          |
"""

from opendata_schema.core.crs import normalise_crs
from opendata_schema.domain.structure import Change, FieldSpec, InferredStructure, SchemaDiff, Severity

ROW_COUNT_TOLERANCE = 0.5


def _change(
    kind: str, severity: Severity, message: str, field: str | None = None, before: object = None, after: object = None
) -> Change:
    return Change(
        kind=kind,
        severity=severity,
        message=message,
        field=field,
        before=None if before is None else str(before),
        after=None if after is None else str(after),
    )


def _field_changes(before: FieldSpec, after: FieldSpec) -> list[Change]:
    changes: list[Change] = []
    name = before.name
    if before.type != after.type:
        if (before.type, after.type) == ("integer", "number"):
            changes.append(
                _change("type_widened", "info", f"{name}: integer widened to number", name, before.type, after.type)
            )
        elif before.type == "null":
            changes.append(
                _change("type_resolved", "info", f"{name}: type became {after.type}", name, before.type, after.type)
            )
        elif after.type == "null":
            changes.append(
                _change("type_lost", "warning", f"{name}: no typed values in the sample", name, before.type, after.type)
            )
        else:
            changes.append(
                _change(
                    "type_changed",
                    "breaking",
                    f"{name}: type {before.type} → {after.type}",
                    name,
                    before.type,
                    after.type,
                )
            )
    if before.required and not after.required:
        changes.append(_change("required_dropped", "warning", f"{name}: no longer required", name, True, False))
    elif after.required and not before.required:
        changes.append(_change("required_added", "info", f"{name}: now required", name, False, True))
    if not before.nullable and after.nullable:
        changes.append(_change("nullable_added", "warning", f"{name}: now nullable", name, False, True))
    elif before.nullable and not after.nullable:
        changes.append(_change("nullable_dropped", "info", f"{name}: no longer nullable", name, True, False))
    if before.role != after.role:
        changes.append(
            _change("role_changed", "info", f"{name}: role {before.role} → {after.role}", name, before.role, after.role)
        )
    if before.description != after.description:
        changes.append(
            _change(
                "description_changed",
                "info",
                f"{name}: description changed",
                name,
                before.description,
                after.description,
            )
        )
    if before.enum and after.enum:
        removed = sorted(set(before.enum) - set(after.enum))
        added = sorted(set(after.enum) - set(before.enum))
        if removed:
            changes.append(
                _change(
                    "enum_removed",
                    "warning",
                    f"{name}: category values gone: {', '.join(removed)}",
                    name,
                    ",".join(removed),
                    None,
                )
            )
        if added:
            changes.append(
                _change(
                    "enum_added",
                    "info",
                    f"{name}: new category values: {', '.join(added)}",
                    name,
                    None,
                    ",".join(added),
                )
            )
    return changes


def diff(baseline: InferredStructure, current: InferredStructure) -> SchemaDiff:
    changes: list[Change] = []
    before = {field.name: field for field in baseline.fields}
    after = {field.name: field for field in current.fields}

    for name in before:
        if name not in after:
            changes.append(
                _change("field_removed", "breaking", f"{name}: field removed", name, before[name].type, None)
            )
    for name in after:
        if name not in before:
            changes.append(
                _change(
                    "field_added", "info", f"{name}: field added ({after[name].type})", name, None, after[name].type
                )
            )
    for name in before:
        if name in after:
            changes.extend(_field_changes(before[name], after[name]))

    common_before = [name for name in before if name in after]
    common_after = [name for name in after if name in before]
    if common_before != common_after:
        changes.append(_change("field_order_changed", "info", "field order changed"))

    crs_before, crs_after = normalise_crs(baseline.crs), normalise_crs(current.crs)
    if crs_before != crs_after:
        if crs_before is None:
            changes.append(_change("crs_detected", "info", f"CRS now known: {crs_after}", None, None, crs_after))
        elif crs_after is None:
            changes.append(
                _change("crs_lost", "warning", f"CRS no longer reported (was {crs_before})", None, crs_before, None)
            )
        else:
            changes.append(
                _change("crs_changed", "breaking", f"CRS {crs_before} → {crs_after}", None, crs_before, crs_after)
            )

    if baseline.geometry_family != current.geometry_family:
        severity: Severity = "warning" if "none" in (baseline.geometry_family, current.geometry_family) else "breaking"
        changes.append(
            _change(
                "geometry_changed",
                severity,
                f"geometry {baseline.geometry_family} → {current.geometry_family}",
                None,
                baseline.geometry_family,
                current.geometry_family,
            )
        )

    if baseline.row_count_estimate and current.row_count_estimate:
        ratio = current.row_count_estimate / baseline.row_count_estimate
        if ratio < 1 - ROW_COUNT_TOLERANCE or ratio > 1 + ROW_COUNT_TOLERANCE:
            changes.append(
                _change(
                    "row_count_changed",
                    "warning",
                    f"row count {baseline.row_count_estimate} → {current.row_count_estimate}",
                    None,
                    baseline.row_count_estimate,
                    current.row_count_estimate,
                )
            )

    return SchemaDiff(
        baseline_fingerprint=baseline.structure_fingerprint,
        current_fingerprint=current.structure_fingerprint,
        changes=tuple(changes),
    )
