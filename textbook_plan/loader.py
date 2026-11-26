"""把 ``data/`` 风格的合成 JSON 资料装载为服务可用的课程目录。

装载时做引用完整性校验：任何悬空引用都会抛出
:class:`~textbook_plan.exceptions.ReferenceUnknownError`，
保证后续规则引擎处理的资料都能解析。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .exceptions import ReferenceUnknownError, UnknownRecordError
from .models import Draft, House, Proposal, Sample, Unit


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _tuplify(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, list):
        return tuple(value)
    return (value,)


class Bundle:
    """一次装载的原始资料集合，附带格式描述。"""

    def __init__(
        self,
        units: Sequence[Mapping[str, Any]],
        houses: Sequence[Mapping[str, Any]],
        drafts: Sequence[Mapping[str, Any]],
        proposals: Sequence[Mapping[str, Any]],
        sample_evidence: Sequence[Mapping[str, Any]],
        format_doc: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.units = [self._unit(row) for row in units]
        self.houses = [self._house(row) for row in houses]
        self.drafts = [self._draft(row) for row in drafts]
        self.proposals = [self._proposal(row) for row in proposals]
        self.samples = [self._sample(row) for row in sample_evidence]
        self.format_doc = format_doc
        self._validate_references()

    @staticmethod
    def _unit(row: Mapping[str, Any]) -> Unit:
        return Unit(
            id=row["id"],
            stage=row["stage"],
            required=bool(row["required"]),
            allows_collaboration=bool(row["allows_collaboration"]),
            title=row["title"],
        )

    @staticmethod
    def _house(row: Mapping[str, Any]) -> House:
        return House(
            id=row["id"],
            stages=tuple(row["stages"]),
            approved=tuple(row["approved"]),
        )

    @staticmethod
    def _draft(row: Mapping[str, Any]) -> Draft:
        return Draft(
            id=row["id"],
            unit=row["unit"],
            version=str(row["version"]),
            accepted_base=_tuplify(row.get("accepted_base")),
            collaborators=_tuplify(row.get("collaborators")),
        )

    @staticmethod
    def _proposal(row: Mapping[str, Any]) -> Proposal:
        return Proposal(
            id=row["id"],
            lead=row["lead"],
            offers=tuple(row["offers"]),
            preferred_due=row.get("preferred_due"),
            partial_replacement=bool(row.get("partial_replacement", False)),
        )

    @staticmethod
    def _sample(row: Mapping[str, Any]) -> Sample:
        return Sample(
            id=row["id"],
            edition=row["edition"],
            submitted=row["submitted"],
            units_covered=_tuplify(row.get("units_covered")),
            digest=row["digest"],
        )

    def _validate_references(self) -> None:
        unit_ids = {unit.id for unit in self.units}
        house_ids = {house.id for house in self.houses}
        draft_ids = {draft.id for draft in self.drafts}

        for draft in self.drafts:
            if draft.unit not in unit_ids:
                raise ReferenceUnknownError(
                    f"卷册 {draft.id} 指向未知单元 {draft.unit}"
                )
            for base in draft.accepted_base:
                if base not in draft_ids:
                    raise ReferenceUnknownError(
                        f"卷册 {draft.id} 依赖未知基础卷 {base}"
                    )
                if base == draft.id:
                    raise ReferenceUnknownError(
                        f"卷册 {draft.id} 不能把自身声明为基础卷"
                    )
            for house in draft.collaborators:
                if house not in house_ids:
                    raise ReferenceUnknownError(
                        f"卷册 {draft.id} 列出未知合作单位 {house}"
                    )

        for proposal in self.proposals:
            if proposal.lead not in house_ids:
                raise ReferenceUnknownError(
                    f"提案 {proposal.id} 的牵头单位 {proposal.lead} 不存在"
                )
            for edition in proposal.offers:
                if edition not in draft_ids:
                    raise ReferenceUnknownError(
                        f"提案 {proposal.id} 承接未知卷册 {edition}"
                    )

        for sample in self.samples:
            if sample.edition not in draft_ids:
                raise ReferenceUnknownError(
                    f"样稿 {sample.id} 对应未知卷册 {sample.edition}"
                )
            for unit_id in sample.units_covered:
                if unit_id not in unit_ids:
                    raise ReferenceUnknownError(
                        f"样稿 {sample.id} 声称覆盖未知单元 {unit_id}"
                    )

        # 基础卷依赖不允许成环，否则没有任何一轮能同时满足。
        by_id = {draft.id: draft for draft in self.drafts}
        visiting: set[str] = set()

        def walk(draft_id: str, stack: tuple[str, ...]) -> None:
            if draft_id in stack:
                cycle = " -> ".join((*stack, draft_id))
                raise ReferenceUnknownError(f"基础卷依赖成环：{cycle}")
            if draft_id in visiting:
                return
            for base in by_id[draft_id].accepted_base:
                walk(base, (*stack, draft_id))
            visiting.add(draft_id)

        for draft in self.drafts:
            walk(draft.id, ())


def load_bundle(source: str | Path | Mapping[str, Any]) -> Bundle:
    """从目录路径或已解析的 JSON 映射装载资料包。

    目录下应包含 ``units.json``、``houses.json``、``drafts.json``、
    ``proposals.json`` 与 ``sample_evidence.json``，可选 ``format.json``。
    """

    if isinstance(source, (str, Path)):
        directory = Path(source)
        if not directory.is_dir():
            raise UnknownRecordError(f"资料目录不存在：{directory}")
        records: dict[str, Any] = {}
        for name in (
            "units",
            "houses",
            "drafts",
            "proposals",
            "sample_evidence",
        ):
            records[name] = _read_json(directory / f"{name}.json")
        format_path = directory / "format.json"
        format_doc = _read_json(format_path) if format_path.exists() else None
    else:
        records = dict(source)
        format_doc = source.get("format")

    return Bundle(
        units=records["units"],
        houses=records["houses"],
        drafts=records["drafts"],
        proposals=records["proposals"],
        sample_evidence=records["sample_evidence"],
        format_doc=format_doc,
    )


def load_catalog(
    service: "object",
    source: str | Path | Mapping[str, Any],
    catalog_id: str,
) -> Bundle:
    """装载资料并在服务中发布为一个课程目录，返回资料包便于断言。"""

    from .service import PlanHandoffService

    if not isinstance(service, PlanHandoffService):
        raise TypeError("load_catalog 需要 PlanHandoffService 实例")

    bundle = load_bundle(source)
    service.publish_catalog(
        catalog_id=catalog_id,
        units=bundle.units,
        houses=bundle.houses,
        drafts=bundle.drafts,
        proposals=bundle.proposals,
        samples=bundle.samples,
    )
    return bundle
