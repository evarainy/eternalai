"""Save proposal: value-free summary → model choices → program checks → card.

The program, not the model, computes every argument's candidate sources from
this session's record (equal values are clues only; the user confirms each
non-typed binding on the card). Fixed values and parameter schemas come only
from the leaf capability contract, and no persisted text may contain a value
seen in the record.
"""

from __future__ import annotations

import itertools
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Annotated, Any, Literal
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.chat_sources import (
    LOCAL_READ_OUTPUT_SCHEMAS,
    LOCAL_READS,
    effective_output_schema,
    has_personal_number,
    source_retention,
)
from app.ports.capability_registry import CapabilitySpec
from app.ports.user_skills import RecordArgRef
from app.user_skills.definition import (
    FORMAT,
    HARD_MAX_ITEMS,
    LABEL_MAX,
    NAME_MAX,
    PURPOSE_MAX,
    RULES_MAX,
    FixedArg,
    ForEachRows,
    ListRows,
    LoopItemRef,
    ParamArg,
    StepOutputRef,
    UserSkillDefinition,
    text_slots,
)
from app.user_skills.session_store import RecordEntry

Path = tuple[str | int, ...]
_SCHEMA_KEYS = ("type", "format", "minLength", "maxLength", "pattern", "minimum", "maximum",
                "enum", "items", "minItems", "maxItems")
MAX_LIST_ITEMS = 50
COMPLETENESS_FIELD = "is_complete"
_TEMPORARY_CONFIG_ARGS = frozenset({
    "range", "period", "all_gates", "gate_id", "gate_name", "metric_key",
    "page", "page_size", "limit", "is_group", "channel_id",
})
_QUERY_VALUE = re.compile(
    r"(?:姓名|名字|搜索词|查询词|关键词)\s*[:：=]\s*([^\n。；;！？!?，,]+)"
    r"|(?:查询|搜索|检索|查(?:找|一下)?)\s*(?:到的|过的|过|了|的)?\s*"
    r"([^\n。；;！？!?]{1,60}?)(?=\s*(?:的|今天|今日|昨天|本月|门禁|进出|出入|[。；;！？!?\n]|$))"
)
_QUERY_SUBJECT = re.compile(
    r"(?:^|[，,。；;\n])\s*(?:(?:请)?(?:把|将))?\s*([^\n。；;！？!?]{1,60}?)"
    r"(?=\s*(?:的)?(?:门禁|进出|出入)记录|"
    r"\s*(?:是|就是)(?:刚才|之前|上次)(?:查到的|查询的|查的|那个人|那位))"
)


class ProposalRejected(ValueError):
    def __init__(self, code: str, label: str, reason: str = "none") -> None:
        super().__init__(code)
        self.code = code
        self.label = label
        self.reason = reason  # closed set, for logs only


# ---------------------------------------------------------------- model input
class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Short = Annotated[str, Field(min_length=1, max_length=LABEL_MAX)]
PathIn = Annotated[list[str | int], Field(max_length=8)]


class ModelStep(_M):
    record_seqs: Annotated[list[int], Field(min_length=1, max_length=HARD_MAX_ITEMS)]
    label: Short


class ModelColumn(_M):
    source: Literal["row", "loop_item", "item_result"]
    path: PathIn
    label: Short


class ModelTable(_M):
    title: Short
    step: int = Field(ge=0, le=5)
    list_path: PathIn | None = None
    columns: Annotated[list[ModelColumn], Field(min_length=1, max_length=20)]


class ModelPreference(_M):
    step: int = Field(ge=0, le=5)
    arg: Annotated[str, Field(min_length=1, max_length=100)]
    choice: Literal["param", "fixed", "step_output", "loop_item"]
    label: Short | None = None


class ModelFieldLabel(_M):
    step: int = Field(ge=0, le=5)
    path: PathIn
    label: Short


class ModelProposal(_M):
    name: Annotated[str, Field(min_length=1, max_length=NAME_MAX)]
    purpose: Annotated[str, Field(min_length=1, max_length=PURPOSE_MAX)]
    rules: Annotated[str, Field(min_length=1, max_length=RULES_MAX)]
    steps: Annotated[list[ModelStep], Field(min_length=1, max_length=6)]
    tables: Annotated[list[ModelTable], Field(min_length=1, max_length=3)]
    preferences: Annotated[list[ModelPreference], Field(max_length=60)] = []
    field_labels: Annotated[list[ModelFieldLabel], Field(max_length=60)] = []


def model_proposal_schema() -> dict[str, Any]:
    """Input schema of the ``propose_user_skill`` tool (native tool call)."""

    return ModelProposal.model_json_schema()


# -------------------------------------------------------------- value walking
def _scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool)) and value is not None


def scalar_paths(value: Any, prefix: Path = ()) -> Iterator[tuple[Path, Any]]:
    """Scalar leaves reachable through objects only (lists are not crossed)."""

    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from scalar_paths(item, (*prefix, str(key)))
    elif _scalar(value):
        yield prefix, value


def list_paths(value: Any, prefix: Path = ()) -> Iterator[tuple[Path, list[Any]]]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from list_paths(item, (*prefix, str(key)))
    elif isinstance(value, list) and value and all(isinstance(i, Mapping) for i in value):
        yield prefix, value



def _replay_paths(value: Any, prefix: Path = ()) -> Iterator[tuple[Path, Any]]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from _replay_paths(item, (*prefix, str(key)))
    elif _scalar(value) or isinstance(value, list) and value and all(map(_scalar, value)):
        yield prefix, value


def _same_replay_value(source: Any, argument: Any) -> bool:
    if isinstance(source, list) and isinstance(argument, list):
        if not argument or not all(map(_scalar, argument)):
            return False
        original = [(type(item), item) for item in source]
        supplied = [(type(item), item) for item in argument]
        return original == supplied or len(set(original)) == len(original) == len(supplied) and (
            set(original) == set(supplied)
        )
    return type(source) is type(argument) and source == argument


def infer_argument_refs(
    record: RecordEntry, earlier: Sequence[RecordEntry],
) -> tuple[RecordArgRef, ...]:
    temporary = source_retention(record.capability_id) == "temporary"
    return tuple(
        RecordArgRef(arg, source.seq, path)
        for arg, value in record.arguments.items()
        if not has_personal_number(value) and (temporary or isinstance(value, list))
        for source in earlier
        for path, sample in _replay_paths(source.data)
        if _same_replay_value(sample, value)
    )


def get_path(value: Any, path: Sequence[str | int]) -> Any:
    for segment in path:
        if isinstance(segment, int) and isinstance(value, list) and 0 <= segment < len(value):
            value = value[segment]
        elif isinstance(segment, str) and isinstance(value, Mapping) and segment in value:
            value = value[segment]
        else:
            return _MISSING
    return value


_MISSING = object()


def _type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, list):
        return "list"
    if isinstance(value, Mapping):
        return "object"
    return "string"


def _norm(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split()).casefold()


# ------------------------------------------------------------------- summary
def summarize(
    records: Sequence[RecordEntry],
    specs: Mapping[str, CapabilitySpec],
    user_texts: Sequence[str],
) -> dict[str, Any]:
    """Value-free summary for the model: names, types, paths, lengths, hints."""

    normalized_user = [_norm(text) for text in user_texts]
    items: list[dict[str, Any]] = []
    hints: list[str] = []
    for record in records:
        spec = specs.get(record.capability_id)
        if spec is not None and record.capability_id in LOCAL_READ_OUTPUT_SCHEMAS:
            output, lists = _schema_outputs(effective_output_schema(spec), record.data, ("data",))
            if record.capability_id == "menjin.search_access":
                # Only names queries have person summaries. A valid empty details page
                # still supplies the columns for future runs of a single-name query.
                lists = [table for table in lists if table["length"]] or [
                    table for table in lists if table["path"] == ["data", "items"]
                ]
        else:
            output = [
                {"path": list(path), "type": _type_name(value)}
                for path, value in scalar_paths(record.data)
            ]
            lists = []
            for path, values in list_paths(record.data):
                fields = sorted({".".join(map(str, p)) for v in values for p, _ in scalar_paths(v)})
                lists.append({
                    "path": list(path), "length": len(values), "item_fields": fields[:40],
                })
        arguments = [
            {"name": name, "type": _type_name(value)} for name, value in record.arguments.items()
        ]
        if spec is not None:
            for name in record.redacted_args:
                kind = (_arg_schema(spec, name) or {}).get("type", "string")
                arguments.append({"name": name, "type": "list" if kind == "array" else kind})
        for ref in record.arg_refs:
            hints.append(
                f"第{record.seq}条的入参 {ref.arg} 来自第{ref.source_seq}条的整个字段 "
                f"{'.'.join(map(str, ref.path))}"
            )
        items.append(
            {
                "seq": record.seq,
                "query": spec.name if spec is not None else "unknown",
                "arguments": arguments,
                "output_fields": output[:60],
                "output_lists": lists[:10],
            }
        )
        for name, value in record.arguments.items():
            if isinstance(value, str) and any(_norm(value) and _norm(value) in u
                                              for u in normalized_user):
                hints.append(f"第{record.seq}条的入参 {name} 与用户消息中说过的内容相同")
            for earlier in records:
                if earlier.seq >= record.seq:
                    continue
                for path, values in list_paths(earlier.data):
                    for element in values:
                        for field_path, field_value in scalar_paths(element):
                            if field_value == value:
                                hints.append(
                                    f"第{record.seq}条的入参 {name} 等于第{earlier.seq}条结果列表 "
                                    f"{'.'.join(map(str, path))} 中某项的 "
                                    f"{'.'.join(map(str, field_path))}"
                                )
                                break
                for path, scalar in scalar_paths(earlier.data):
                    if scalar == value:
                        hints.append(
                            f"第{record.seq}条的入参 {name} 等于第{earlier.seq}条结果的 "
                            f"{'.'.join(map(str, path))}"
                        )
    groups: dict[str, list[int]] = {}
    for record in records:
        groups.setdefault(record.capability_id, []).append(record.seq)
    return {
        # First, so a cut summary keeps it: one step per distinct query, in order
        # (the same query repeated = one per-item step).
        "suggested_steps": list(groups.values()),
        "hints": sorted(set(hints))[:80],
        "records": items,
    }


# ------------------------------------------------------------ candidate model
@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    kind: Literal["param", "fixed", "omit", "step_output", "loop_item"]
    label: str
    schema: dict[str, Any] | None = None
    value: Any = None
    step: int | None = None
    path: Path = ()
    list_path: Path = ()


def _arg_schema(spec: CapabilitySpec, arg: str) -> dict[str, Any] | None:
    properties = spec.input_schema.get("properties")
    if not isinstance(properties, Mapping) or not isinstance(properties.get(arg), Mapping):
        return None
    source = properties[arg]
    return {key: source[key] for key in _SCHEMA_KEYS if key in source}


def _fixed_kind(spec: CapabilitySpec, arg: str, value: Any) -> str | None:
    properties = spec.input_schema.get("properties")
    prop = properties.get(arg) if isinstance(properties, Mapping) else None
    if not isinstance(prop, Mapping):
        return None
    if "default" in prop and prop["default"] == value:
        return "omit"
    if isinstance(prop.get("enum"), list) and value in prop["enum"]:
        return "fixed"
    if "const" in prop and prop["const"] == value:
        return "fixed"
    if prop.get("type") == "boolean" and isinstance(value, bool):
        return "fixed"
    return None


def _contract_values(spec: CapabilitySpec) -> set[str]:
    """Enum/const literals of the contract; excluded from the sample-value check."""

    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for key in ("enum",):
                if isinstance(node.get(key), list):
                    found.update(_norm(str(v)) for v in node[key])
            if "const" in node:
                found.add(_norm(str(node["const"])))
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(spec.input_schema)
    walk(spec.output_schema)
    return found


def _contract_text(spec: CapabilitySpec) -> str:
    """Normalized names, titles and descriptions of a capability contract."""

    parts = [spec.name, spec.short_description or ""]

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            parts.extend(str(node[key]) for key in ("title", "description")
                         if isinstance(node.get(key), str))
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(spec.input_schema)
    walk(spec.output_schema)
    return "|".join(_norm(part) for part in parts)


def sample_values(records: Iterable[RecordEntry], exempt: set[str]) -> set[str]:
    values: set[str] = set()

    def collect(node: Any) -> None:
        if isinstance(node, Mapping):
            for item in node.values():
                collect(item)
        elif isinstance(node, list):
            for item in node:
                collect(item)
        elif isinstance(node, bool) or node is None:
            return
        elif isinstance(node, (str, int, float)):
            text = _norm(str(node))
            if len(text) >= 2 and text not in exempt:
                values.add(text)

    for record in records:
        collect(record.arguments)
        collect(record.data)
    return values


def check_texts(texts: Sequence[str], samples: set[str]) -> None:
    for text in texts:
        normalized = _norm(text)
        if has_personal_number(text) or any(sample in normalized for sample in samples):
            raise ProposalRejected(
                "sample_value_in_text", "名称、说明或标题里出现了本次查询的具体内容，请改成一般说法"
            )


def _query_terms(message: str) -> set[str]:
    phrases = [
        *(value for pair in _QUERY_VALUE.findall(message) for value in pair if value),
        *_QUERY_SUBJECT.findall(message),
    ]
    return {
        term
        for phrase in phrases
        for part in re.split(r"[,，、]|以及|和|与", phrase)
        if len(term := _norm(part.strip(" \t\"'“”‘’「」《》"))) >= 2
    }


# ------------------------------------------------------------ output schema
def _deref(root: Mapping[str, Any], node: Any) -> Any:
    seen = 0
    while isinstance(node, Mapping) and isinstance(node.get("$ref"), str) and seen < 10:
        ref = node["$ref"]
        if not ref.startswith("#/"):
            return None
        target: Any = root
        for part in ref[2:].split("/"):
            target = target.get(part) if isinstance(target, Mapping) else None
        node, seen = target, seen + 1
    return node


def _branches(root: Mapping[str, Any], node: Any) -> list[Mapping[str, Any]]:
    node = _deref(root, node)
    if not isinstance(node, Mapping):
        return []
    variants = node.get("anyOf") or node.get("oneOf")
    if isinstance(variants, list):
        return [b for v in variants for b in _branches(root, v)]
    return [node]


def schema_at(root: Mapping[str, Any], path: Sequence[str | int]) -> list[Mapping[str, Any]]:
    """Schema nodes ``path`` can reach in a leaf's exposed output (empty: not exposed)."""

    nodes = _branches(root, root)
    for segment in path:
        following: list[Mapping[str, Any]] = []
        for node in nodes:
            if isinstance(segment, int):
                if node.get("type") == "array":
                    following += _branches(root, node.get("items"))
            else:
                properties = node.get("properties")
                if isinstance(properties, Mapping) and segment in properties:
                    following += _branches(root, properties[segment])
        nodes = following
    return nodes



def _output_paths(
    root: Mapping[str, Any], path: Path = (),
) -> Iterator[tuple[Path, Mapping[str, Any]]]:
    for node in schema_at(root, path):
        if node.get("type") == "object":
            for name in node.get("properties", {}):
                yield from _output_paths(root, (*path, name))
        elif node.get("type") not in (None, "null"):
            yield path, node


def _schema_outputs(
    root: Mapping[str, Any], sample: Mapping[str, Any], prefix: Path = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    fields = []
    lists = []
    for path, node in _output_paths(root, prefix):
        kind = node["type"]
        if kind == "array":
            item_root = _list_items(root, path)
            if item_root is not None and item_root.get("type") == "object":
                value = get_path(sample, path)
                lists.append({
                    "path": list(path), "length": len(value) if isinstance(value, list) else None,
                    "item_fields": [
                        ".".join(map(str, field)) for field, _ in _output_paths(item_root)
                        if _displayable(item_root, field)
                    ][:40],
                })
                continue
            kind = "list"
        fields.append({"path": list(path), "type": "number" if kind == "integer" else kind})
    return fields, lists


def _has_type(nodes: Sequence[Mapping[str, Any]], kind: str) -> bool:
    return any(node.get("type") == kind for node in nodes)


def _list_items(root: Mapping[str, Any], path: Sequence[str | int]) -> Mapping[str, Any] | None:
    """A root for one element of the list at ``path`` (keeps ``$defs`` for references)."""

    for node in schema_at(root, path):
        if node.get("type") == "array":
            for item in _branches(root, node.get("items")):
                return {**item, "$defs": root.get("$defs", {})}
    return None


def _exposed(root: Mapping[str, Any], path: Sequence[str | int]) -> bool:
    return bool(schema_at(root, path))


_SCALAR_TYPES = {"string", "integer", "number", "boolean"}


def _node_kinds(node: Mapping[str, Any]) -> set[str]:
    """Value kinds a schema node allows: its ``type`` (string or list) or its literal values."""

    declared = node.get("type")
    if isinstance(declared, str):
        return {declared}
    if isinstance(declared, list):
        return {str(item) for item in declared}
    literals = node["enum"] if isinstance(node.get("enum"), list) else (
        [node["const"]] if "const" in node else None
    )
    if literals is None:
        return {"unknown"}
    return {
        "null" if value is None else "boolean" if isinstance(value, bool)
        else "number" if isinstance(value, (int, float))
        else "string" if isinstance(value, str) else "object"
        for value in literals
    }


def _displayable(root: Mapping[str, Any], path: Sequence[str | int]) -> bool:
    """A column must reach a scalar (what a cell can show), never an object or a list."""

    kinds = {kind for node in schema_at(root, path) for kind in _node_kinds(node)}
    return bool(path) and bool(kinds & _SCALAR_TYPES) and kinds <= _SCALAR_TYPES | {"null"}


# ------------------------------------------------------------------- proposal
@dataclass(frozen=True)
class _Step:
    capability_id: str
    fingerprint: str
    label: str
    seqs: tuple[int, ...]


def build_proposal(
    records: Sequence[RecordEntry],
    raw: Mapping[str, Any],
    specs: Mapping[str, CapabilitySpec],
    fingerprints: Mapping[str, str],
    *,
    message: str = "",
    private_values: Iterable[str] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (card view, internal snapshot). Raises ``ProposalRejected``."""

    protected = any(
        source_retention(record.capability_id) == "temporary" or record.redacted_args
        for record in records
    )
    records = tuple(record for record in records if record.reason_code is None)
    if not records:
        raise ProposalRejected(
            "no_record", "这次会话还没有可以保存的查询，请先完成一次查询"
        )
    try:
        model = ModelProposal.model_validate(raw)
    except ValidationError as error:
        where = "；".join(
            f"{'.'.join(map(str, item['loc']))}（{item['type']}）" for item in error.errors()[:4]
        )
        raise ProposalRejected(
            "proposal_invalid", f"提案格式不对：{where}", "schema"
        ) from None
    sample_records, private_terms = _proposal_samples(records, private_values)
    protected = protected or any(record.redacted_args for record in sample_records.values())
    by_seq = {record.seq: record for record in records}
    used: set[int] = set()
    steps: list[_Step] = []
    for item in model.steps:
        found = [by_seq.get(seq) for seq in item.record_seqs]
        if (
            any(entry is None for entry in found)
            or used & set(item.record_seqs)
            or len(set(item.record_seqs)) != len(item.record_seqs)
        ):
            raise ProposalRejected(
                "proposal_invalid", "提案引用了不存在或重复的查询记录 seq", "record_seqs"
            )
        entries = [entry for entry in found if entry is not None]
        capability_ids = {entry.capability_id for entry in entries}
        if len(capability_ids) != 1:
            raise ProposalRejected(
                "proposal_invalid",
                f"seq {'、'.join(map(str, item.record_seqs))} 是不同的查询，"
                "不能放进同一个 steps 项；请按 suggested_steps 每种查询各占一个 steps 项，"
                "并各给一张表格",
                "mixed_step",
            )
        capability_id = capability_ids.pop()
        spec = specs.get(capability_id)
        recorded = {entry.capability_fingerprint for entry in entries}
        if spec is None or recorded != {fingerprints.get(capability_id)}:
            raise ProposalRejected("capability_changed", "依赖的查询已经变化，请重新查询一次再保存")
        used.update(item.record_seqs)
        label = spec.name[:LABEL_MAX] if protected else item.label
        steps.append(_Step(capability_id, recorded.pop(), label, tuple(item.record_seqs)))
    exempt: set[str] = set()
    for spec in specs.values():
        exempt |= _contract_values(spec)
    contract_text = "".join(_contract_text(spec) for spec in specs.values())
    # A value that is also the contract's own wording (e.g. a source named like the
    # query) is a general term, not something this run found.
    samples = {s for s in sample_values(sample_records.values(), exempt) if s not in contract_text}
    rejected_text = samples
    if protected:
        rejected_text = samples | private_terms | {
            term for term in _query_terms(message) if term not in contract_text
        }
    field_labels = {(f.step, tuple(f.path)): f.label for f in model.field_labels}
    check_texts(
        [model.name, model.purpose, model.rules,
         *(item.label for item, step in zip(model.steps, steps, strict=True)
           if source_retention(step.capability_id) != "temporary"),
         *(t.title for t in model.tables), *(c.label for t in model.tables for c in t.columns),
         *field_labels.values()],
        rejected_text,
    )

    def field_label(step: int, path: Path, *, fallback: str = "其中一项数据") -> str:
        spec = specs[steps[step].capability_id]
        label = None if protected else field_labels.get((step, path))
        if label:
            return label
        root = effective_output_schema(spec)
        nodes = schema_at(root, path)
        if not nodes:
            for length in range(1, len(path)):
                items = _list_items(root, path[:length])
                if items is not None:
                    nodes = schema_at(items, path[length:])
                    break
        for node in nodes:
            for key in ("title", "description"):
                if isinstance(node.get(key), str) and 0 < len(node[key]) <= LABEL_MAX:
                    return str(node[key])
        return fallback

    preferences = {(p.step, p.arg): p for p in model.preferences}
    bindings: list[dict[str, Any]] = []
    internal_bindings: list[dict[str, Any]] = []
    params_view: list[dict[str, Any]] = []
    offers: list[dict[str, Any]] = []
    loop_item_schemas: dict[int, dict[tuple[int, Path], Mapping[str, Any]]] = {}
    for index, step in enumerate(steps):
        spec = specs[step.capability_id]
        group = [sample_records[seq] for seq in step.seqs]
        names = sorted({
            name for entry in group for name in (*entry.arguments, *entry.redacted_args)
        })
        step_loop_candidates = False
        for arg in names:
            values = [entry.arguments.get(arg) for entry in group]
            redacted = any(arg in entry.redacted_args for entry in group)
            candidates: list[Candidate] = []
            schema = _arg_schema(spec, arg)
            binding_id = f"b{len(internal_bindings) + 1}"
            pref = preferences.get((index, arg))
            referenced = any(ref.arg == arg for entry in group for ref in entry.arg_refs)
            arg_label = _input_label(spec, arg, protected=protected)
            if not protected and not redacted and not referenced and pref and pref.label:
                check_texts([pref.label], rejected_text)
                arg_label = pref.label
            if schema is not None:
                candidates.append(Candidate(f"{binding_id}.param", "param", "每次填写", schema))
            distinct = {json.dumps(v, sort_keys=True, default=str) for v in values}
            if not redacted and len(distinct) == 1:
                kind = _fixed_kind(spec, arg, values[0])
                if kind == "fixed":
                    candidates.append(Candidate(f"{binding_id}.fixed", "fixed", "固定不变",
                                                value=values[0]))
                elif kind == "omit":
                    candidates.append(Candidate(f"{binding_id}.fixed", "omit", "使用系统默认",
                                                value=values[0]))
            for earlier in range(index):
                if len(steps[earlier].seqs) != 1:
                    continue
                source_seq = steps[earlier].seqs[0]
                source = sample_records[source_seq].data
                source_schema = effective_output_schema(specs[steps[earlier].capability_id])
                if len(group) == 1:
                    paths = {
                        ref.path for ref in group[0].arg_refs
                        if ref.arg == arg and ref.source_seq == source_seq
                    }
                    if not redacted:
                        paths.update(
                            path for path, value in scalar_paths(source) if value == values[0]
                        )
                    for path in sorted(paths, key=str):
                        if _exposed(source_schema, path):
                            label = field_label(earlier, path)
                            candidates.append(Candidate(
                                f"{binding_id}.s{earlier}.{len(candidates)}", "step_output",
                                f"来自「{steps[earlier].label}」结果的「{label}」",
                                step=earlier, path=path,
                            ))
                if redacted:
                    continue
                for list_path, elements in list_paths(source):
                    item_schema = _list_items(source_schema, list_path)
                    if item_schema is None:
                        continue
                    fields = {p for element in elements for p, _ in scalar_paths(element)}
                    for field_path in sorted(fields, key=str):
                        pool = [get_path(element, field_path) for element in elements]
                        if _exposed(item_schema, field_path) and _distinct_items(values, pool):
                            sources = loop_item_schemas.setdefault(index, {})
                            sources[earlier, list_path] = item_schema
                            candidates.append(Candidate(
                                f"{binding_id}.l{earlier}.{len(candidates)}", "loop_item",
                                f"对「{steps[earlier].label}」的每一条，取其「"
                                f"{field_label(earlier, (*list_path, *field_path))}」",
                                step=earlier, path=field_path, list_path=list_path,
                            ))
                            step_loop_candidates = True
            if not candidates:
                raise ProposalRejected("binding_unresolvable", f"「{arg_label}」无法确定怎么填写")
            prefill = candidates[0] if redacted and len(candidates) == 1 else _prefill(
                candidates, pref, len(group),
            )
            bindings.append({
                "binding_id": binding_id,
                "step_index": index,
                "step_label": step.label,
                "arg_label": arg_label,
                "source_kind": prefill.kind if prefill else "undetermined",
                "source_label": prefill.label if prefill else "来源未定，请选择",
                "candidates": [{"candidate_id": c.candidate_id, "kind": c.kind, "label": c.label}
                               for c in candidates],
                "prefill": prefill.candidate_id if prefill else None,
            })
            param = next((c for c in candidates if c.kind == "param"), None)
            if param is not None:
                params_view.append({"binding_id": binding_id, "label": arg_label,
                                    "schema": param.schema, "required": True})
            internal_bindings.append({
                "binding_id": binding_id, "step": index, "arg": arg, "label": arg_label,
                "values": values if any(c.kind == "loop_item" for c in candidates) else [],
                "candidates": [c.__dict__ for c in candidates],
            })
        if step_loop_candidates:
            offers.append({"offer_id": f"f{index}", "step_index": index, "step_label": step.label,
                           "list_label": "前一步列表里的每一条", "prefilled": len(step.seqs) > 1})
    columns_view: list[dict[str, Any]] = []
    tables_internal: list[dict[str, Any]] = []
    for t_index, table in enumerate(model.tables):
        if table.step >= len(steps):
            raise ProposalRejected(
                "proposal_invalid",
                f"表格「{table.title}」的 step={table.step} 不存在：step 是 steps 数组的下标，"
                f"从 0 开始，只能是 0 到 {len(steps) - 1}，不是记录的 seq",
                "table_step",
            )
        _check_table(
            table, specs[steps[table.step].capability_id], by_seq[steps[table.step].seqs[0]].data,
            loop_items=loop_item_schemas.get(table.step, {}).values() if protected else None,
        )
        table_id = f"t{t_index + 1}"
        if protected:
            # A later proposal may no longer have the raw lookup value to check.
            spec = specs[steps[table.step].capability_id]
            table = table.model_copy(update={
                "title": spec.name[:LABEL_MAX],
                "columns": [
                    column.model_copy(update={
                        "label": field_label(
                            table.step, (*(table.list_path or ()), *column.path),
                            fallback=".".join(map(str, column.path))[:LABEL_MAX] or "其中一项数据",
                        ),
                    })
                    for column in table.columns
                ],
            })
        tables_internal.append({"table_id": table_id, **table.model_dump(mode="json")})
        for c_index, column in enumerate(table.columns):
            columns_view.append({"column_id": f"{table_id}.c{c_index + 1}",
                                 "table_id": table_id, "label": column.label})
    draft = {"name": model.name, "purpose": model.purpose, "rules": model.rules}
    if protected:
        selected_specs = [specs[cid] for cid in dict.fromkeys(s.capability_id for s in steps)]
        joined_names = "与".join(spec.name for spec in selected_specs)
        draft = {
            "name": joined_names[:NAME_MAX],
            "purpose": "。".join(
                spec.short_description or spec.name for spec in selected_specs
            )[:PURPOSE_MAX],
            "rules": f"按填写条件依次执行{joined_names}，展示各项查询返回的结果。"[:RULES_MAX],
        }
    proposal_id = str(uuid4())
    view = {
        "kind": "proposal",
        "proposal_id": proposal_id,
        "steps": [{"step_label": s.label, "system_label": _system_label(specs[s.capability_id])}
                  for s in steps],
        "params": params_view,
        "bindings": bindings,
        "for_each_offers": offers,
        "column_options": columns_view,
        "check_offers": [
            {"offer_id": t["table_id"], "table_title": t["title"], "step_index": t["step"],
             "step_label": steps[t["step"]].label}
            for t in tables_internal if _checkable(t)
        ],
        "draft": draft,
        "update_targets": [],
        "rejections": [
            {"code": "record_omitted", "label": f"提案未包含第 {record.seq} 条查询"}
            for record in records if record.seq not in used
        ],
    }
    internal = {
        "proposal_id": proposal_id,
        "steps": [
            {**s.__dict__, "output_schema": effective_output_schema(specs[s.capability_id]),
             "data": sample_records[s.seqs[0]].data if len(s.seqs) == 1 else None}
            for s in steps
        ],
        "bindings": internal_bindings,
        "tables": tables_internal,
        "samples": sorted(samples),
    }
    return view, internal


def private_strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value} if value.strip() else set()
    if isinstance(value, Mapping):
        return {term for item in value.values() for term in private_strings(item)}
    if isinstance(value, (list, tuple)):
        return {term for item in value for term in private_strings(item)}
    return set()


def temporary_argument_redactions(
    arguments: Mapping[str, Any], refs: Sequence[RecordArgRef],
) -> set[str]:
    return (arguments.keys() - _TEMPORARY_CONFIG_ARGS) | {ref.arg for ref in refs}


def strip_private_sample(value: Any, terms: set[str], personal_numbers: bool) -> Any:
    if not terms and not personal_numbers:
        return value
    if isinstance(value, dict):
        return {
            key: strip_private_sample(item, terms, personal_numbers)
            for key, item in value.items()
            if strip_private_sample(key, terms, personal_numbers) is not None
        }
    if isinstance(value, list):
        return [strip_private_sample(item, terms, personal_numbers) for item in value]
    if personal_numbers and has_personal_number(value):
        return None
    if isinstance(value, str) and terms:
        normalized = _norm(value)
        if any(term in normalized for term in terms):
            return None
    return value


def redact_record_arguments(
    record: RecordEntry, terms: set[str], personal_numbers: bool,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    redacted = set(record.redacted_args)
    arguments = {}
    for arg, value in record.arguments.items():
        if arg in redacted or strip_private_sample(value, terms, personal_numbers) != value:
            redacted.add(arg)
        else:
            arguments[arg] = value
    return arguments, tuple(sorted(redacted))


def _proposal_samples(
    records: Sequence[RecordEntry], private_values: Iterable[str],
) -> tuple[dict[int, RecordEntry], set[str]]:
    by_seq = {record.seq: record for record in records}
    private = set(private_values)
    redactions: dict[int, tuple[str, ...]] = {}
    for record in records:
        redacted = set(record.redacted_args)
        if source_retention(record.capability_id) == "temporary":
            redacted.update(temporary_argument_redactions(record.arguments, record.arg_refs))
            redacted.update(name for name, value in record.arguments.items()
                            if has_personal_number(value))
            for arg in redacted:
                private.update(private_strings(record.arguments.get(arg)))
        for ref in record.arg_refs:
            if ref.arg in redacted and (source := by_seq.get(ref.source_seq)):
                private.update(private_strings(get_path(source.data, ref.path)))
        redactions[record.seq] = tuple(sorted(redacted))
    terms = {_norm(value) for value in private if value.strip()}
    samples = {}
    for record in records:
        personal_number = any(map(has_personal_number, record.arguments.values()))
        record = replace(record, redacted_args=redactions[record.seq])
        arguments, redacted_args = redact_record_arguments(record, terms, personal_number)
        temporary = source_retention(record.capability_id) == "temporary"
        data = {} if temporary else strip_private_sample(record.data, terms, personal_number)
        samples[record.seq] = replace(
            record, arguments=arguments, data=data, redacted_args=redacted_args,
        )
    return samples, terms


def _input_label(spec: CapabilitySpec, arg: str, *, protected: bool) -> str:
    properties = spec.input_schema.get("properties")
    prop = properties.get(arg) if isinstance(properties, Mapping) else None
    if isinstance(prop, Mapping):
        for key in ("title", "description"):
            if isinstance(prop.get(key), str) and 0 < len(prop[key]) <= LABEL_MAX:
                return str(prop[key])
    fallback = arg[:LABEL_MAX] if protected else "查询条件"
    return {"name": "姓名", "names": "姓名列表", "query": "搜索词",
            "keyword": "关键词"}.get(arg, fallback)


def _system_label(spec: CapabilitySpec) -> str:
    local = LOCAL_READS.get(spec.capability_id)
    source = local.source if local is not None else spec.target_system
    return {
        "oa": "OA", "u8": "财务系统", "hikvision_ivms": "安防系统", "zhzx": "指挥中心",
        "zhyw": "综合业务", "menjin": "智能门禁", "erp": "ERP", "tijian": "职工体检",
        "desk": "案头", "work": "工作事项", "business_platform": "业务平台",
    }.get(source or "", "业务系统")


def _prefill(
    candidates: Sequence[Candidate], pref: ModelPreference | None, group_size: int
) -> Candidate | None:
    """Preselect only an unambiguous choice; several possible sources are left to the user."""

    if pref is not None and pref.choice == "param":
        return next((c for c in candidates if c.kind == "param"), None)
    sources = [c for c in candidates if c.kind != "param"]
    if len(sources) != 1:
        return None
    only = sources[0]
    if only.kind == "loop_item" and group_size < 2:
        return None
    return only


def _assign_distinct(options: Sequence[Sequence[int]]) -> bool:
    """Each recorded call can be given its own list element (bipartite matching)."""

    owner: dict[int, int] = {}

    def place(call: int, seen: set[int]) -> bool:
        for element in options[call]:
            if element in seen:
                continue
            seen.add(element)
            if element not in owner or place(owner[element], seen):
                owner[element] = call
                return True
        return False

    return all(place(call, set()) for call in range(len(options)))


def _distinct_items(values: Sequence[Any], pool: Sequence[Any]) -> bool:
    """Each recorded value matches a different list element (a loop, not one item reused)."""

    return _assign_distinct([[i for i, v in enumerate(pool) if v == value] for value in values])


def _check_table(
    table: ModelTable, spec: CapabilitySpec, sample: Any, *,
    loop_items: Iterable[Mapping[str, Any]] | None = None,
) -> None:
    """Every column path must be exposed by the leaf; list tables need a real list."""

    root = effective_output_schema(spec)
    sources = {column.source for column in table.columns}

    def invalid(reason: str) -> ProposalRejected:
        return ProposalRejected(
            "table_path_invalid",
            f"表格「{table.title}」引用了这一步查询结果里没有的内容。"
            f"这一步可用的列表与列：{_list_fields_hint(root)}。"
            "列表表格的 list_path 填列表路径，columns 的 source 都填 row，"
            "path 填列名（相对列表里的一项，例如 [\"title\"]）；"
            "如果这张表格对应的是另一步，检查 step 是不是填成了 seq",
            reason,
        )

    if "row" in sources:
        if sources != {"row"}:
            raise invalid("mixed_sources")
        if not table.list_path:
            raise invalid("no_list_path")
        items = _list_items(root, table.list_path)
        if items is None or (
            spec.capability_id not in LOCAL_READ_OUTPUT_SCHEMAS
            and not isinstance(get_path(sample, table.list_path), list)
        ):
            raise invalid("list_path")
        if not all(_displayable(items, column.path) for column in table.columns):
            raise invalid("row_column")
    else:
        if loop_items is not None:
            if table.list_path:
                raise invalid("unexpected_list_path")
            paths = [column.path for column in table.columns if column.source == "loop_item"]
            if paths and not any(
                all(_displayable(items, path) for path in paths) for items in loop_items
            ):
                raise invalid("loop_item_column")
        if any(
            column.source == "item_result" and not _displayable(root, column.path)
            for column in table.columns
        ):
            raise invalid("item_result_column")


def _list_fields_hint(root: Mapping[str, Any]) -> str:
    """Field names (never values) of the top-level lists a leaf exposes."""

    _, lists = _schema_outputs(root, {})
    hints = [
        f'list_path {json.dumps(item["path"], ensure_ascii=False)}，列 '
        + "、".join(item["item_fields"])
        for item in lists
    ]
    return "；".join(hints) or "无"


def _checkable(table: Mapping[str, Any]) -> bool:
    """A plain list table (not per item) can carry the user's list checks."""

    return table.get("list_path") is not None and all(
        column["source"] == "row" for column in table["columns"]
    )


def _checks(
    raw: Sequence[Any], tables: Mapping[str, Mapping[str, Any]], kept: set[str]
) -> list[tuple[int, dict[str, Any]]]:
    """(step index, assertion) of the user's checks; strict, else ``check_invalid``."""

    invalid = ProposalRejected("check_invalid", "结果检查的设置不正确，请重新选择")
    chosen: list[tuple[int, dict[str, Any]]] = []
    seen: set[tuple[int, str]] = set()
    for item in raw:
        if not isinstance(item, Mapping) or not set(item) <= {"offer_id", "op", "value"}:
            raise invalid
        offer = item.get("offer_id")
        table = tables.get(offer) if isinstance(offer, str) else None
        op = item.get("op")
        if table is None or not _checkable(table) or table["table_id"] not in kept:
            raise invalid
        if op == "non_empty":
            if "value" in item:
                raise invalid
            assertion: dict[str, Any] = {"op": op}
        elif op == "max_count":
            value = item.get("value")
            if type(value) is not int or not 1 <= value <= HARD_MAX_ITEMS:
                raise invalid
            assertion = {"op": op, "value": value}
        else:
            raise invalid
        if (table["step"], op) in seen:
            raise ProposalRejected("check_invalid", "同一项查询的同一种检查只能设一个")
        seen.add((table["step"], op))
        assertion["ref"] = {"source": "step_output", "step_id": f"s{table['step'] + 1}",
                            "path": list(table["list_path"])}
        chosen.append((table["step"], assertion))
    return chosen


# ----------------------------------------------------------- trial compile
class TrialChoices(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    binding_choices: dict[str, str]
    for_each_choices: dict[str, bool] = {}
    column_ids: list[str]
    inputs: dict[str, Any] = {}
    # Length is checked by the service, as for rename (``name_invalid``).
    name: Annotated[str, StringConstraints(strip_whitespace=True)]
    purpose: Annotated[str, Field(min_length=1, max_length=PURPOSE_MAX)]
    rules: Annotated[str, Field(min_length=1, max_length=RULES_MAX)]
    checks: list[Any] = []


def compile_trial(
    internal: Mapping[str, Any], choices: TrialChoices, max_items: int = MAX_LIST_ITEMS
) -> tuple[UserSkillDefinition, dict[str, Any]]:
    """Definition + inputs (by parameter name) from the user's card choices."""

    samples = set(internal["samples"])
    steps = internal["steps"]
    param_names: dict[str, str] = {}
    params: list[dict[str, Any]] = []
    arguments: list[dict[str, Any]] = [{} for _ in steps]
    loops: dict[int, tuple[int, Path]] = {}
    loop_fields: dict[int, list[tuple[Path, list[Any]]]] = {}
    for binding in internal["bindings"]:
        chosen = choices.binding_choices.get(binding["binding_id"])
        candidate = next((c for c in binding["candidates"] if c["candidate_id"] == chosen), None)
        if candidate is None:
            raise ProposalRejected("binding_unconfirmed", f"请确认「{binding['label']}」怎么填写")
        index = binding["step"]
        kind = candidate["kind"]
        if kind == "param":
            name = f"p{len(params) + 1}"
            param_names[binding["binding_id"]] = name
            params.append({"name": name, "label": binding["label"],
                           "schema": candidate["schema"], "required": True})
            arguments[index][binding["arg"]] = {"source": "param", "name": name}
        elif kind == "fixed":
            arguments[index][binding["arg"]] = {"source": "fixed", "value": candidate["value"]}
        elif kind == "step_output":
            arguments[index][binding["arg"]] = {"source": "step_output",
                                                 "step_id": f"s{candidate['step'] + 1}",
                                                 "path": list(candidate["path"])}
        elif kind == "loop_item":
            loop_source = (candidate["step"], tuple(candidate["list_path"]))
            if loops.setdefault(index, loop_source) != loop_source:
                raise ProposalRejected("binding_conflict", "同一步只能对一个列表逐条查询")
            arguments[index][binding["arg"]] = {"source": "loop_item",
                                                 "path": list(candidate["path"])}
            loop_fields.setdefault(index, []).append(
                (tuple(candidate["path"]), list(binding["values"]))
            )
        # omit: the capability default applies; the argument is not sent.
    # All per-item arguments of one call must come from the same list element, and the
    # recorded calls from different elements: otherwise the loop would run other queries.
    for index, fields in loop_fields.items():
        loop_step, list_path = loops[index]
        elements = get_path(steps[loop_step]["data"], list_path)
        calls = len(fields[0][1])
        if not isinstance(elements, list) or not _assign_distinct([
            [
                position for position, element in enumerate(elements)
                if all(get_path(element, path) == values[call] for path, values in fields)
            ]
            for call in range(calls)
        ]):
            raise ProposalRejected(
                "loop_mismatch", "逐条查询的几个填写项不是来自列表里的同一条，请重新选择来源"
            )
    for index in range(len(steps)):
        offered = f"f{index}"
        if offered in choices.for_each_choices and (
            choices.for_each_choices[offered] != (index in loops)
        ):
            raise ProposalRejected("for_each_conflict", "「逐条查询」的选择与来源选择不一致")
    step_specs = []
    for index, step in enumerate(steps):
        spec: dict[str, Any] = {
            "step_id": f"s{index + 1}",
            "capability_id": step["capability_id"],
            "capability_fingerprint": step["fingerprint"],
            "label": step["label"],
            "arguments": arguments[index],
        }
        if index in loops:
            loop_step, list_path = loops[index]
            spec["for_each"] = {
                "items": {"source": "step_output", "step_id": f"s{loop_step + 1}",
                          "path": list(list_path)},
                "max_items": max_items,
            }
        step_specs.append(spec)
    selected = set(choices.column_ids)
    completeness: dict[int, dict[str, Any]] = {}
    tables = []
    kept: set[str] = set()
    for table in internal["tables"]:
        columns = [
            {"label": column["label"], "ref": {"source": column["source"],
                                               "path": column["path"]}}
            for c_index, column in enumerate(table["columns"])
            if f"{table['table_id']}.c{c_index + 1}" in selected
        ]
        if not columns:
            continue
        step_index = table["step"]
        per_item = any(c["source"] != "row" for c in table["columns"])
        if per_item != (step_index in loops):
            raise ProposalRejected(
                "table_loop_mismatch", f"表格「{table['title']}」需要与「逐条查询」的选择一致"
            )
        if step_index in loops:
            loop_step, list_path = loops[step_index]
            items = _list_items(steps[loop_step]["output_schema"], list_path)
            if items is None or not all(
                _displayable(items, c["ref"]["path"]) for c in columns
                if c["ref"]["source"] == "loop_item"
            ):
                raise ProposalRejected(
                    "table_path_invalid", f"表格「{table['title']}」引用了查询结果里没有的内容"
                )
            rows: dict[str, Any] = {"for_each_step": f"s{step_index + 1}"}
        else:
            rows = {"list": {"source": "step_output", "step_id": f"s{step_index + 1}",
                             "path": table["list_path"]}}
            if _has_type(
                schema_at(steps[step_index]["output_schema"], [COMPLETENESS_FIELD]), "boolean"
            ):
                completeness[step_index] = {
                    "op": "complete",
                    "ref": {"source": "step_output", "step_id": f"s{step_index + 1}",
                            "path": [COMPLETENESS_FIELD]},
                }
        tables.append({"table_id": table["table_id"], "title": table["title"],
                       "rows": rows, "columns": columns})
        if step_index not in loops:
            kept.add(table["table_id"])
    if not tables:
        raise ProposalRejected("no_columns", "请至少选择一列要显示的内容")
    # Leaves that report their own completeness get the ``complete`` check automatically;
    # the user's list checks are added beside it.
    for index, assertion in completeness.items():
        step_specs[index].setdefault("assert", []).append(assertion)
    by_id = {table["table_id"]: table for table in internal["tables"]}
    for index, assertion in _checks(choices.checks, by_id, kept):
        step_specs[index].setdefault("assert", []).append(assertion)
    try:
        definition = UserSkillDefinition.model_validate({
            "format": FORMAT, "params": params, "steps": step_specs,
            "output": {"tables": tables},
        })
    except ValidationError:
        raise ProposalRejected("definition_invalid", "这样的组合无法保存，请调整来源或列") from None
    check_texts([choices.name, choices.purpose, choices.rules, *text_slots(definition)], samples)
    inputs = {param_names[b]: v for b, v in choices.inputs.items() if b in param_names}
    return definition, inputs


# ------------------------------------------------------- regenerate (rebase)
_LOWER_BOUNDS = ("minLength", "minItems", "minimum")
_UPPER_BOUNDS = ("maxLength", "maxItems", "maximum")
_EXACT_KEYS = ("pattern", "format", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")
_COMBINATORS = ("allOf", "not", "if", "then", "else", "dependentSchemas")


def _strict_nodes(
    root: Mapping[str, Any], path: Sequence[str | int]
) -> list[Mapping[str, Any]] | None:
    """Every schema branch ``path`` must end at, or None when a value is not guaranteed.

    Each named segment must be a required property of every branch on the way;
    an index segment can never be proven in range.
    """

    nodes = _branches(root, root)
    for segment in path:
        if isinstance(segment, int) or not nodes:
            return None
        following: list[Mapping[str, Any]] = []
        for node in nodes:
            properties, required = node.get("properties"), node.get("required")
            if not (isinstance(properties, Mapping) and segment in properties
                    and isinstance(required, list) and segment in required):
                return None
            branches = _branches(root, properties[segment])
            if not branches:
                return None
            following += branches
        nodes = following
    return nodes or None


def _strict_list_root(
    root: Mapping[str, Any], path: Sequence[str | int]
) -> Mapping[str, Any] | None:
    """A root for one element of the always-present list at ``path``."""

    nodes = _strict_nodes(root, path)
    if nodes is None or any(node.get("type") != "array" for node in nodes):
        return None
    items = [branch for node in nodes for branch in _branches(root, node.get("items"))]
    return {"anyOf": items, "$defs": root.get("$defs", {})} if items else None


def _literals(node: Mapping[str, Any]) -> list[Any] | None:
    """The finite values ``node`` allows (``enum`` and ``const`` together intersect)."""

    values = list(node["enum"]) if isinstance(node.get("enum"), list) else None
    if "const" in node:
        values = [node["const"]] if values is None or node["const"] in values else []
    return values


_REFS = ("$ref", "$dynamicRef", "$recursiveRef")
_SCHEMA_MAPS = frozenset({"properties", "patternProperties", "dependentSchemas"})
_SUBSCHEMAS = frozenset({
    "items", "prefixItems", "additionalProperties", "contains", "propertyNames",
    "unevaluatedItems", "unevaluatedProperties", "not", "if", "then", "else",
    "anyOf", "oneOf", "allOf",
})


def _schema_parts(node: Any) -> Iterator[Mapping[str, Any]]:
    """``node`` and every subschema validating with it uses (definitions and data aside)."""

    if not isinstance(node, Mapping):
        return
    yield node
    for key, value in node.items():
        if key in _SCHEMA_MAPS and isinstance(value, Mapping):
            for sub in value.values():
                yield from _schema_parts(sub)
        elif key in _SUBSCHEMAS:
            for sub in value if isinstance(value, list) else [value]:
                yield from _schema_parts(sub)


def _decidable(
    source: Mapping[str, Any], target: Mapping[str, Any], checker: FormatChecker
) -> bool:
    """Neither schema needs the outer document; every format is one ``checker`` verifies."""

    for part in itertools.chain(_schema_parts(source), _schema_parts(target)):
        fmt = part.get("format")
        if any(key in part for key in _REFS) or (
            isinstance(fmt, str) and fmt not in checker.checkers
        ):
            return False
    return True


def _finite_fits(
    source: Mapping[str, Any],
    target: Mapping[str, Any],
    values: Sequence[Any],
    checker: FormatChecker,
    source_checked: bool,
) -> bool:
    """Each value ``source`` really delivers is valid for the whole ``target``.

    The target is checked with formats, as inputs are. A filled-in value was
    format-checked by the runner; a step output is not, so all its listed values count.
    """

    try:
        own = Draft202012Validator(
            dict(source), format_checker=checker if source_checked else None
        )
        validator = Draft202012Validator(dict(target), format_checker=checker)
        return all(validator.is_valid(value) for value in values if own.is_valid(value))
    except SchemaError:
        return False


# Target keywords the open (non-finite) comparison below decides itself.
_COMPARED = frozenset(
    {"type", "items", "enum", "const", *_LOWER_BOUNDS, *_UPPER_BOUNDS, *_EXACT_KEYS}
)


def _node_fits(
    source: Mapping[str, Any],
    target: Mapping[str, Any],
    checker: FormatChecker,
    source_checked: bool,
) -> bool:
    """Every value ``source`` delivers is accepted by ``target`` (decidable subset only)."""

    if any(key in target for key in _COMBINATORS) or any(key in source for key in _COMBINATORS):
        return False
    if not _decidable(source, target, checker):
        return False
    values = _literals(source)
    if values is not None:
        # A finite source is decided exactly: each of its values against the whole target.
        return _finite_fits(source, target, values, checker, source_checked)
    kinds, accepted = _node_kinds(source), _node_kinds(target)
    if "number" in accepted:
        accepted = accepted | {"integer"}
    if "unknown" in kinds or "unknown" in accepted or not kinds <= accepted:
        return False
    if _literals(target) is not None:
        return False
    # Any other constraint is decided only when the source states the very same one.
    if any(
        source.get(key) != value
        for key, value in target.items()
        if key not in _COMPARED and key not in _ANNOTATIONS
    ):
        return False
    if "items" in target:
        items, wanted = source.get("items"), target["items"]
        if not (
            isinstance(items, Mapping)
            and isinstance(wanted, Mapping)
            and _node_fits(items, wanted, checker, source_checked)
        ):
            return False
    for key in _LOWER_BOUNDS:
        if key in target and not (key in source and source[key] >= target[key]):
            return False
    for key in _UPPER_BOUNDS:
        if key in target and not (key in source and source[key] <= target[key]):
            return False
    return all(key not in target or source.get(key) == target[key] for key in _EXACT_KEYS)


def _values_fit(
    sources: Sequence[Mapping[str, Any]] | None,
    targets: Sequence[Mapping[str, Any]],
    *,
    source_checked: bool,
) -> bool:
    """``source_checked``: the source values were format-checked (a filled-in value)."""

    checker = FormatChecker()
    return bool(sources) and bool(targets) and all(
        any(_node_fits(source, target, checker, source_checked) for target in targets)
        for source in sources or ()
    )



def _scalar_arrays_fit(
    sources: Sequence[Mapping[str, Any]] | None, targets: Sequence[Mapping[str, Any]],
) -> bool:
    """Check the shape of dynamic arrays; the gateway validates bounds at each run."""
    if not sources:
        return False

    def kinds(node: Mapping[str, Any]) -> set[str]:
        item = node.get("items")
        if node.get("type") != "array" or not isinstance(item, Mapping):
            return set()
        declared = _node_kinds(item)
        return declared if declared <= _SCALAR_TYPES else set()

    accepted = [kinds(target) for target in targets]
    for kinds_set in accepted:
        if "number" in kinds_set:
            kinds_set.add("integer")
    return all(
        bool(source_kinds := kinds(source)) and any(source_kinds <= target for target in accepted)
        for source in sources
    )


def _plain(root: Mapping[str, Any], node: Any) -> Mapping[str, Any] | None:
    """``node`` with local references followed, or None when a reference has company.

    A ``$ref`` beside any keyword other than an annotation would add constraints
    the referenced schema alone does not show; that is not decidable here.
    """

    for _ in range(10):
        if not isinstance(node, Mapping):
            return None
        ref = node.get("$ref")
        if not isinstance(ref, str):
            return node
        if not set(node) - {"$ref"} <= _ANNOTATIONS or not ref.startswith("#/"):
            return None
        target: Any = root
        for part in ref[2:].split("/"):
            target = target.get(part) if isinstance(target, Mapping) else None
        node = target
    return None


_ANNOTATIONS = frozenset({"title", "description", "default", "examples"})
# Input-root keywords that cannot constrain one declared property's values.
_PLAIN_ROOT = frozenset({"type", "properties", "required", "additionalProperties", "$defs",
                         "$schema", "$id", "title", "description"})
_UNION_FREE = _COMBINATORS + ("oneOf", "anyOf")


def _property(spec: CapabilitySpec, arg: str) -> list[Mapping[str, Any]] | None:
    """The new argument as plain alternatives, or None when that is not decidable.

    Accepted: a plain schema (local ``$ref`` with only annotations beside it) or
    a bare ``anyOf`` of such schemas with only annotations beside it (e.g. an
    optional field). ``oneOf``/``allOf``/``not``, constraints next to a union or
    a reference, and an input root that itself combines schemas are refused.
    """

    root = spec.input_schema
    properties = root.get("properties")
    prop = _plain(root, properties.get(arg)) if isinstance(properties, Mapping) else None
    if prop is None or any(key in prop for key in _COMBINATORS + ("oneOf",)):
        return None
    variants = prop.get("anyOf")
    if variants is None:
        return [prop]
    if not isinstance(variants, list) or not set(prop) - {"anyOf"} <= _ANNOTATIONS:
        return None
    plain: list[Mapping[str, Any]] = []
    for variant in variants:
        node = _plain(root, variant)
        if node is None or any(key in node for key in _UNION_FREE):
            return None
        plain.append(node)
    return plain


def _fixed_fits(spec: CapabilitySpec, arg: str, value: Any) -> bool:
    """The saved fixed value is valid for the whole new argument and still a fixed choice."""

    properties = spec.input_schema.get("properties")
    prop = properties.get(arg) if isinstance(properties, Mapping) else None
    if not isinstance(prop, Mapping) or _fixed_kind(spec, arg, value) is None:
        return False
    schema = {**prop, "$defs": spec.input_schema.get("$defs", {})}
    try:
        return Draft202012Validator(schema).is_valid(value)
    except SchemaError:
        return False


def rebase_definition(
    definition: UserSkillDefinition,
    specs: Mapping[str, CapabilitySpec],
    fingerprints: Mapping[str, str],
) -> UserSkillDefinition:
    """The same saved structure, checked against and pinned to the current contracts.

    Only what can be decided is accepted; anything not provably compatible is
    refused (``regenerate_failed``) and the saved version is kept.
    """

    def refuse(reason: str) -> ProposalRejected:
        return ProposalRejected(
            "regenerate_failed", "查询合同变化较大，请在聊天里重新查询后保存新版本", reason
        )

    params = {param.name: param for param in definition.params}
    steps = {step.step_id: step for step in definition.steps}

    def output(step_id: str) -> Mapping[str, Any]:
        return effective_output_schema(specs[steps[step_id].capability_id])

    for step in definition.steps:
        spec = specs.get(step.capability_id)
        if spec is None or spec.type != "query":
            raise refuse("leaf")
    loop_roots: dict[str, Mapping[str, Any]] = {}
    for step in definition.steps:
        spec = specs[step.capability_id]
        if not set(spec.input_schema) <= _PLAIN_ROOT:
            raise refuse("argument")
        required = spec.input_schema.get("required")
        if isinstance(required, list) and not set(required) <= set(step.arguments):
            raise refuse("required")
        if step.for_each is not None:
            loop_root = _strict_list_root(
                output(step.for_each.items.step_id), step.for_each.items.path
            )
            if loop_root is None:
                raise refuse("for_each")
            loop_roots[step.step_id] = loop_root
        for arg, source in step.arguments.items():
            targets = _property(spec, arg)
            if targets is None:
                raise refuse("argument")
            if isinstance(source, ParamArg):
                fits = _values_fit(
                    [params[source.name].schema_], targets, source_checked=True
                )
            elif isinstance(source, FixedArg):
                fits = _fixed_fits(spec, arg, source.value)
            elif isinstance(source, StepOutputRef):
                nodes = _strict_nodes(output(source.step_id), source.path)
                fits = _values_fit(nodes, targets, source_checked=False) or _scalar_arrays_fit(
                    nodes, targets,
                )
            else:
                assert isinstance(source, LoopItemRef)
                loop_root = loop_roots.get(step.step_id)
                fits = loop_root is not None and _values_fit(
                    _strict_nodes(loop_root, source.path), targets, source_checked=False
                )
            if not fits:
                raise refuse("argument")
        for assertion in step.assertions:
            nodes = _strict_nodes(output(step.step_id), assertion.ref.path)
            kind = "boolean" if assertion.op == "complete" else "array"
            if nodes is None or any(node.get("type") != kind for node in nodes):
                raise refuse("assertion")
    for table in definition.output.tables:
        rows = table.rows
        roots: dict[str, Mapping[str, Any] | None]
        if isinstance(rows, ListRows):
            roots = {"row": _strict_list_root(output(rows.list.step_id), rows.list.path)}
        else:
            assert isinstance(rows, ForEachRows)
            roots = {"loop_item": loop_roots.get(rows.for_each_step),
                     "item_result": output(rows.for_each_step)}
        for column in table.columns:
            root = roots.get(column.ref.source)
            # Cells may be empty: a displayable column only has to reach a scalar.
            if root is None or not _displayable(root, column.ref.path):
                raise refuse("column")
    dumped = definition.model_dump(mode="json", by_alias=True)
    for step in dumped["steps"]:
        step["capability_fingerprint"] = fingerprints[step["capability_id"]]
    return UserSkillDefinition.model_validate(dumped)


__all__ = (
    "ProposalRejected",
    "TrialChoices",
    "build_proposal",
    "check_texts",
    "compile_trial",
    "infer_argument_refs",
    "model_proposal_schema",
    "rebase_definition",
    "summarize",
)
