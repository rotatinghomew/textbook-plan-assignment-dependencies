"""计划交接服务门面。

:class:`PlanHandoffService` 把课程目录、轮次、提案、承接、样稿、审核与
改派动作统一编排到追加式事件账本上，并向编写方与办公室提供查询视图。

设计要点：

* 规则判定全部委托 :mod:`textbook_plan.engine`，服务只负责状态落地；
* 每个写动作都有 ``command_id``，重复提交返回首次回执而不重复占用范围；
* 相互依赖的承接只能原子确认，失败时异常文本给出真正欠缺的范围；
* 改派不只补空单元，还通过 :class:`~textbook_plan.models.Impact`
  明确每条已锁定跨册引用是继续、待更改还是不能如期兼容。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from .engine import (
    CatalogView,
    advanceable_units,
    compute_impacts,
    resolve_dependencies,
    validate_confirmation_batch,
    evaluate_round,
)
from .enums import ImpactKind, ReviewState, UndertakingState
from .exceptions import (
    AlreadyConfirmedError,
    ConflictingCommitmentError,
    PlanRuleError,
    ScopeNotHeldError,
    UnknownRecordError,
)
from .ledger import EventLedger
from .models import (
    Decision,
    Draft,
    Event,
    House,
    Impact,
    Proposal,
    Round,
    Sample,
    Unit,
    Undertaking,
)


@dataclass
class CatalogState:
    """一个课程目录在服务内的全部工作状态。"""

    catalog_id: str
    units: dict[str, Unit] = field(default_factory=dict)
    houses: dict[str, House] = field(default_factory=dict)
    drafts: dict[str, Draft] = field(default_factory=dict)
    proposals: dict[tuple[str, str], Proposal] = field(default_factory=dict)
    """已提交提案，键为 ``(轮次编号, 提案编号)``；同一编号可在不同轮次重投。"""
    reference_proposals: dict[str, Proposal] = field(default_factory=dict)
    """资料中随附的提案模板/历史提案，供按编号提交时引用。"""
    samples: dict[str, Sample] = field(default_factory=dict)
    """已登记入账的样稿（由 submit_sample 写入）。"""
    reference_samples: dict[str, Sample] = field(default_factory=dict)
    """资料中随附的样稿凭证，供按编号登记时引用。"""
    rounds: dict[str, Round] = field(default_factory=dict)
    round_proposals: dict[str, list[str]] = field(default_factory=dict)
    undertakings: dict[tuple[str, str], Undertaking] = field(default_factory=dict)
    reviews: dict[str, tuple[ReviewState, tuple[str, ...]]] = field(default_factory=dict)
    """卷册版次 -> （审核状态, 有效覆盖单元）。"""
    impacts: list[Impact] = field(default_factory=list)


@dataclass
class SampleReceipt:
    """交样回执；``accepted`` 为 False 表示承诺已解除，资料留痕但不占用范围。"""

    sample_id: str
    edition_id: str
    accepted: bool
    on_time: bool
    units_covered: tuple[str, ...]
    note: str


@dataclass
class WriterView:
    """编写方接口：现在有权继续的单元、引用版次与所欠资料。"""

    house_id: str
    undertakings: list[Undertaking]
    can_continue: list[dict[str, Any]]
    referenced_editions: dict[str, list[str]]
    owed_materials: list[dict[str, Any]]


@dataclass
class OfficeView:
    """办公室接口：目录全景、缺口与既有立项的演变轨迹。"""

    catalog_id: str
    rounds: list[Round]
    undertakings: list[Undertaking]
    coverage_gaps: list[dict[str, Any]]
    backfill_pool: list[dict[str, Any]]
    impacts: list[Impact]
    evolution: list[dict[str, Any]]


class PlanHandoffService:
    def __init__(self, clock: Optional[Callable[[], str]] = None) -> None:
        self.ledger = EventLedger(clock=clock)
        self._catalogs: dict[str, CatalogState] = {}
        self._command_seq = 0

    # ------------------------------------------------------------------
    # 目录与基础资料
    # ------------------------------------------------------------------

    def publish_catalog(
        self,
        catalog_id: str,
        units: Iterable[Unit],
        houses: Iterable[House],
        drafts: Iterable[Draft],
        proposals: Iterable[Proposal] = (),
        samples: Iterable[Sample] = (),
        command_id: Optional[str] = None,
    ) -> str:
        """办公室发布新课程目录：可衔接单元、依赖关系与应承担覆盖。"""

        catalog = CatalogState(catalog_id=catalog_id)
        catalog.units = {unit.id: unit for unit in units}
        catalog.houses = {house.id: house for house in houses}
        catalog.drafts = {draft.id: draft for draft in drafts}
        # 随目录装载的提案只是参考资料，提交动作才让它进入具体轮次。
        catalog.reference_proposals = {
            proposal.id: proposal for proposal in proposals
        }
        catalog.samples = {}
        catalog.reference_samples = {sample.id: sample for sample in samples}

        command_id = command_id or self._next_command("publish_catalog")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached

        def action() -> str:
            self._catalogs[catalog_id] = catalog
            return catalog_id

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "catalog_published",
            {
                "catalog_id": catalog_id,
                "units": list(catalog.units),
                "houses": list(catalog.houses),
                "drafts": list(catalog.drafts),
            },
            action,
        )
        return result.value

    @property
    def catalog_ids(self) -> tuple[str, ...]:
        return tuple(self._catalogs)

    def _catalog(self, catalog_id: str) -> CatalogState:
        try:
            return self._catalogs[catalog_id]
        except KeyError as exc:
            raise UnknownRecordError(f"未知课程目录：{catalog_id}") from exc

    def _view(self, catalog_id: str) -> CatalogView:
        state = self._catalog(catalog_id)
        # 同一提案编号在不同轮次内容相同（来自同一模板），扁平映射即可；
        # 轮次归属由 round_proposals 单独维护。
        flat_proposals = {
            proposal_id: proposal
            for (_round, proposal_id), proposal in state.proposals.items()
        }
        return CatalogView(
            catalog_id=catalog_id,
            units=state.units,
            houses=state.houses,
            drafts=state.drafts,
            proposals=flat_proposals,
            undertakings=state.undertakings,
            round_proposals=state.round_proposals,
        )

    def _next_command(self, prefix: str) -> str:
        self._command_seq += 1
        return f"{prefix}-{self._command_seq}"

    def _replayed(self, command_id: Optional[str]) -> Optional[Any]:
        """命令若已执行过，直接返回首次回执，保证重放不再做前置校验。"""
        if command_id is not None and self.ledger.has_command(command_id):
            return self.ledger.result_of(command_id)
        return None

    # ------------------------------------------------------------------
    # 轮次与提案
    # ------------------------------------------------------------------

    def open_round(
        self,
        catalog_id: str,
        round_id: str,
        stage: str,
        command_id: Optional[str] = None,
    ) -> Round:
        state = self._catalog(catalog_id)
        command_id = command_id or self._next_command("open_round")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        if round_id in state.rounds:
            raise AlreadyConfirmedError(f"轮次 {round_id} 已开放")
        round_obj = Round(
            id=round_id, stage=stage, opened_at=self.ledger._clock(), closed=False
        )

        def action() -> Round:
            state.rounds[round_id] = round_obj
            state.round_proposals[round_id] = []
            return round_obj

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "round_opened",
            {"round_id": round_id, "stage": stage},
            action,
        )
        return result.value

    def close_round(
        self, catalog_id: str, round_id: str, command_id: Optional[str] = None
    ) -> Round:
        state = self._catalog(catalog_id)
        command_id = command_id or self._next_command("close_round")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        round_obj = self._round(state, round_id)

        def action() -> Round:
            state.rounds[round_id] = Round(
                id=round_obj.id,
                stage=round_obj.stage,
                opened_at=round_obj.opened_at,
                closed=True,
            )
            return state.rounds[round_id]

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "round_closed",
            {"round_id": round_id},
            action,
        )
        return result.value

    def submit_proposal(
        self,
        catalog_id: str,
        round_id: str,
        proposal: "Proposal | str",
        command_id: Optional[str] = None,
    ) -> list[Decision]:
        """编写单位提交承接组合，立即返回各卷册的可行性评估。

        ``proposal`` 可以是新建的 :class:`~textbook_plan.models.Proposal`，
        也可以是目录资料中随附提案的编号。评估只给结论
        （可确认/可改投/需要搭配/只能等待），不产生承接承诺。
        """

        state = self._catalog(catalog_id)
        self._round(state, round_id)
        if isinstance(proposal, str):
            reference = state.reference_proposals.get(proposal)
            if reference is None:
                raise UnknownRecordError(f"资料中没有提案模板：{proposal}")
            proposal = reference
        command_id = command_id or self._next_command(f"submit-{proposal.id}")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        proposal_key = (round_id, proposal.id)
        if proposal_key in state.proposals:
            raise AlreadyConfirmedError(
                f"提案 {proposal.id} 在轮次 {round_id} 已提交"
            )
        if proposal.lead not in state.houses:
            raise UnknownRecordError(f"未知牵头单位：{proposal.lead}")
        for edition_id in proposal.offers:
            if edition_id not in state.drafts:
                raise UnknownRecordError(f"未知卷册版次：{edition_id}")

        def action() -> list[Decision]:
            state.proposals[(round_id, proposal.id)] = proposal
            state.round_proposals[round_id].append(proposal.id)
            return [
                decision
                for decision in evaluate_round(self._view(catalog_id), round_id)
                if decision.proposal_id == proposal.id
            ]

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "proposal_submitted",
            {
                "round_id": round_id,
                "proposal_id": proposal.id,
                "lead": proposal.lead,
                "offers": list(proposal.offers),
            },
            action,
        )
        return result.value

    def evaluate(self, catalog_id: str, round_id: str) -> list[Decision]:
        """办公室视角：对一轮内全部提案逐卷册给出处置理由。"""
        state = self._catalog(catalog_id)
        self._round(state, round_id)
        return evaluate_round(self._view(catalog_id), round_id)

    @staticmethod
    def _round(state: CatalogState, round_id: str) -> Round:
        try:
            return state.rounds[round_id]
        except KeyError as exc:
            raise UnknownRecordError(f"未知轮次：{round_id}") from exc

    # ------------------------------------------------------------------
    # 确认承接（原子）
    # ------------------------------------------------------------------

    def confirm(
        self,
        catalog_id: str,
        round_id: str,
        proposal_ids: Iterable[str],
        command_id: Optional[str] = None,
    ) -> list[Undertaking]:
        """原子确认一组提案的承接。

        相互依赖的承接必须同时成立：任何资格、排他、共同承诺或依赖缺口
        都会整批拒绝，并指出真正欠缺的范围，不产生半套承诺。
        """

        state = self._catalog(catalog_id)
        self._round(state, round_id)
        proposal_ids = list(proposal_ids)
        command_id = command_id or self._next_command(
            "confirm-" + "_".join(proposal_ids)
        )
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        for proposal_id in proposal_ids:
            if (round_id, proposal_id) not in state.proposals:
                raise UnknownRecordError(
                    f"轮次 {round_id} 中没有提案：{proposal_id}"
                )

        drafts = validate_confirmation_batch(
            self._view(catalog_id), round_id, proposal_ids
        )

        def action() -> list[Undertaking]:
            created: list[Undertaking] = []
            for draft in drafts:
                proposal = next(
                    state.proposals[(round_id, pid)]
                    for pid in proposal_ids
                    if draft.id in state.proposals[(round_id, pid)].offers
                )
                key = (round_id, draft.id)
                if key in state.undertakings:
                    raise AlreadyConfirmedError(
                        f"卷册 {draft.id} 在轮次 {round_id} 已确认承接"
                    )
                houses = tuple(
                    dict.fromkeys([proposal.lead, *draft.collaborators])
                )
                undertaking = Undertaking(
                    round_id=round_id,
                    edition_id=draft.id,
                    unit_id=draft.unit,
                    lead_house=proposal.lead,
                    houses=houses,
                    due=proposal.preferred_due,
                    base_editions=tuple(draft.accepted_base),
                )
                state.undertakings[key] = undertaking
                created.append(undertaking)
            return created

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "undertakings_confirmed",
            {
                "round_id": round_id,
                "proposal_ids": proposal_ids,
                "editions": [draft.id for draft in drafts],
            },
            action,
        )
        return result.value

    # ------------------------------------------------------------------
    # 交样与审核
    # ------------------------------------------------------------------

    def submit_sample(
        self,
        catalog_id: str,
        sample: "Sample | str",
        command_id: Optional[str] = None,
    ) -> SampleReceipt:
        """登记样稿。按时交样让对应单元具备进入下一阶段的前提。

        ``sample`` 可以是新建 :class:`~textbook_plan.models.Sample`，也可以
        是资料中随附凭证的编号。若承接已解除/撤回，资料仍原样留痕（可在
        事件账本中查到 digest），但不会据此重新占用建设范围。
        """

        state = self._catalog(catalog_id)
        if isinstance(sample, str):
            reference = state.reference_samples.get(sample)
            if reference is None:
                raise UnknownRecordError(f"资料中没有样稿凭证：{sample}")
            sample = reference
        command_id = command_id or self._next_command(f"sample-{sample.id}")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        if sample.id in state.samples:
            raise AlreadyConfirmedError(f"样稿 {sample.id} 已登记")
        if sample.edition not in state.drafts:
            raise UnknownRecordError(f"样稿对应未知卷册：{sample.edition}")

        def action() -> SampleReceipt:
            state.samples[sample.id] = sample
            undertaking = self._view(catalog_id).undertaking_for_edition(
                sample.edition
            )
            if undertaking is None or not undertaking.is_active:
                return SampleReceipt(
                    sample_id=sample.id,
                    edition_id=sample.edition,
                    accepted=False,
                    on_time=False,
                    units_covered=tuple(sample.units_covered),
                    note="承接已解除或不存在，资料留痕但不恢复任何建设范围",
                )

            on_time = undertaking.due is None or sample.submitted <= undertaking.due
            undertaking.sample_id = sample.id
            undertaking.on_time = on_time
            if on_time:
                undertaking.state = UndertakingState.SAMPLE_DUE
            return SampleReceipt(
                sample_id=sample.id,
                edition_id=sample.edition,
                accepted=True,
                on_time=on_time,
                units_covered=tuple(sample.units_covered),
                note=(
                    "按时交样，单元可在审核后进入下一阶段"
                    if on_time
                    else f"交样晚于约定期限 {undertaking.due}，不触发阶段推进"
                ),
            )

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "sample_submitted",
            {
                "sample_id": sample.id,
                "edition": sample.edition,
                "submitted": sample.submitted,
                "digest": sample.digest,
                "units_covered": list(sample.units_covered),
            },
            action,
        )
        return result.value

    def record_review(
        self,
        catalog_id: str,
        edition_id: str,
        effective_coverage: Iterable[str],
        command_id: Optional[str] = None,
    ) -> Undertaking:
        """审核组认定样稿的实际有效覆盖（允许窄于承诺）。"""

        state = self._catalog(catalog_id)
        view = self._view(catalog_id)
        command_id = command_id or self._next_command(f"review-{edition_id}")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        if state.drafts.get(edition_id) is None:
            raise UnknownRecordError(f"未知卷册版次：{edition_id}")
        undertaking = view.undertaking_for_edition(edition_id)
        if undertaking is None or not undertaking.is_active:
            raise ScopeNotHeldError(f"卷册 {edition_id} 没有有效承接，无法审核")
        coverage = tuple(effective_coverage)
        promised = {undertaking.unit_id, *sample_units(state, edition_id)}
        for unit_id in coverage:
            if unit_id not in state.units:
                raise UnknownRecordError(f"审核覆盖未知单元：{unit_id}")
            if unit_id not in promised:
                raise PlanRuleError(
                    f"审核有效覆盖 {unit_id} 超出 {edition_id} 的承诺范围"
                )

        def action() -> Undertaking:
            undertaking.review_state = ReviewState.EFFECTIVE
            undertaking.effective_coverage = coverage
            state.reviews[edition_id] = (ReviewState.EFFECTIVE, coverage)
            if set(coverage) < promised:
                undertaking.state = UndertakingState.NARROWED
            return undertaking

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "review_recorded",
            {"edition": edition_id, "effective_coverage": list(coverage)},
            action,
        )
        return result.value

    def withdraw_review(
        self,
        catalog_id: str,
        edition_id: str,
        command_id: Optional[str] = None,
    ) -> Undertaking:
        """审核撤回先到：承诺与资料保留，审核结论失效且不重复占用范围。"""

        state = self._catalog(catalog_id)
        view = self._view(catalog_id)
        command_id = command_id or self._next_command(f"withdraw-{edition_id}")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        undertaking = view.undertaking_for_edition(edition_id)
        if undertaking is None or not undertaking.is_active:
            raise ScopeNotHeldError(f"卷册 {edition_id} 没有有效承接，无法撤回")
        if undertaking.review_state is not ReviewState.EFFECTIVE:
            raise PlanRuleError(f"卷册 {edition_id} 没有可撤回的有效审核")

        def action() -> Undertaking:
            undertaking.review_state = ReviewState.WITHDRAWN
            undertaking.effective_coverage = ()
            state.reviews[edition_id] = (ReviewState.WITHDRAWN, ())
            # 撤回后回到"已交样待审"，样稿资料仍保留。
            undertaking.state = (
                UndertakingState.SAMPLE_DUE
                if undertaking.on_time
                else UndertakingState.CONFIRMED
            )
            return undertaking

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "review_withdrawn",
            {"edition": edition_id},
            action,
        )
        return result.value

    # ------------------------------------------------------------------
    # 解除与补选改派
    # ------------------------------------------------------------------

    def release_undertaking(
        self,
        catalog_id: str,
        edition_id: str,
        reason: str,
        command_id: Optional[str] = None,
    ) -> Undertaking:
        """按规定解除承接：建设范围回到待补，承诺事件仍保留在账本。"""

        state = self._catalog(catalog_id)
        command_id = command_id or self._next_command(f"release-{edition_id}")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        undertaking = self._view(catalog_id).undertaking_for_edition(edition_id)
        if undertaking is None:
            raise ScopeNotHeldError(f"卷册 {edition_id} 没有可解除的有效承接")

        def action() -> Undertaking:
            undertaking.state = UndertakingState.RELEASED
            return undertaking

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "undertaking_released",
            {"edition": edition_id, "unit": undertaking.unit_id, "reason": reason},
            action,
        )
        return result.value

    def backfill(
        self,
        catalog_id: str,
        round_id: str,
        replacement_edition_id: str,
        lead_house: str,
        due: Optional[str] = None,
        command_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """办公室补选替代出版方，并对已锁定的下游安排逐条给出影响。

        返回 ``{"undertaking": ..., "impacts": [...], "applied": {...}}``；
        不能如期兼容的下游承接被放回待补计划，待更改的保留为待修订。
        """

        state = self._catalog(catalog_id)
        self._round(state, round_id)
        command_id = command_id or self._next_command(
            f"backfill-{replacement_edition_id}"
        )
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        view = self._view(catalog_id)
        draft = state.drafts.get(replacement_edition_id)
        if draft is None:
            raise UnknownRecordError(f"未知替代卷册：{replacement_edition_id}")
        unit = state.units[draft.unit]
        house = state.houses.get(lead_house)
        if house is None:
            raise UnknownRecordError(f"未知替代出版方：{lead_house}")

        holder = view.holder_of_exclusive(unit.id)
        if holder is not None:
            raise AlreadyConfirmedError(
                f"单元 {unit.id} 仍由 {holder.edition_id} 有效承接，"
                f"须先按规定解除才能补选"
            )
        if unit.stage not in house.stages or unit.id not in house.approved:
            raise ConflictingCommitmentError(
                f"补选单位 {lead_house} 不具备单元 {unit.id} 的承接资格"
            )

        # 替代卷自身的基础卷依赖仍须闭合，否则报出真正欠缺的范围。
        missing, unpaired = resolve_dependencies(
            view, replacement_edition_id, round_id, frozenset()
        )
        if missing or unpaired:
            raise ConflictingCommitmentError(
                "补选无法成立，欠缺范围："
                + "、".join([*missing, *unpaired])
            )

        impacts = compute_impacts(view, unit.id, replacement_edition_id)

        def action() -> dict[str, Any]:
            houses = tuple(dict.fromkeys([lead_house, *draft.collaborators]))
            undertaking = Undertaking(
                round_id=round_id,
                edition_id=replacement_edition_id,
                unit_id=unit.id,
                lead_house=lead_house,
                houses=houses,
                due=due,
                base_editions=tuple(draft.accepted_base),
            )
            state.undertakings[(round_id, replacement_edition_id)] = undertaking

            applied: dict[str, str] = {}
            for impact in impacts:
                downstream = view.undertaking_for_edition(
                    impact.downstream_edition
                )
                if downstream is None:
                    continue
                if impact.kind is ImpactKind.INCOMPATIBLE:
                    downstream.state = UndertakingState.RELEASED
                    applied[impact.downstream_edition] = (
                        ImpactKind.INCOMPATIBLE.value
                    )
                elif impact.kind is ImpactKind.PENDING_CHANGE:
                    downstream.locked_references = True
                    applied[impact.downstream_edition] = (
                        ImpactKind.PENDING_CHANGE.value
                    )
                else:
                    applied[impact.downstream_edition] = ImpactKind.CONTINUE.value

            state.impacts.extend(impacts)
            return {
                "undertaking": undertaking,
                "impacts": impacts,
                "applied": applied,
            }

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "backfill_assigned",
            {
                "round_id": round_id,
                "edition": replacement_edition_id,
                "unit": unit.id,
                "lead": lead_house,
                "impacts": [
                    {
                        "downstream": impact.downstream_edition,
                        "kind": impact.kind.value,
                    }
                    for impact in impacts
                ],
            },
            action,
        )
        return result.value

    def amend_reference(
        self,
        catalog_id: str,
        edition_id: str,
        new_base_edition_id: str,
        accept_new_version: bool,
        command_id: Optional[str] = None,
    ) -> Undertaking:
        """下游分册处理"待更改"：修订跨册引用，或声明接受新版基础卷。

        未锁定引用且接受新版时安排继续；锁定引用必须显式修订版次。
        """

        state = self._catalog(catalog_id)
        command_id = command_id or self._next_command(f"amend-{edition_id}")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        view = self._view(catalog_id)
        undertaking = view.undertaking_for_edition(edition_id)
        if undertaking is None or not undertaking.is_active:
            raise ScopeNotHeldError(f"卷册 {edition_id} 没有有效承接，无法操作")
        draft = state.drafts[edition_id]
        base_unit = state.drafts[new_base_edition_id].unit
        accepted = [
            base_id
            for base_id in draft.accepted_base
            if state.drafts[base_id].unit == base_unit
        ]

        def action() -> Undertaking:
            if accept_new_version and not undertaking.locked_references:
                undertaking.locked_references = False
                return undertaking
            if new_base_edition_id not in accepted:
                raise ConflictingCommitmentError(
                    f"卷册 {edition_id} 声明可引用的基础卷不含 "
                    f"{new_base_edition_id}，不能如此修订"
                )
            target = view.undertaking_for_edition(new_base_edition_id)
            if target is None or not target.is_active:
                raise ConflictingCommitmentError(
                    f"基础卷 {new_base_edition_id} 没有有效承接，引用无法更改"
                )
            # 修订后的引用版次落到承接记录上，编写方视图可直接查到。
            remaining = tuple(
                base_id
                for base_id in undertaking.base_editions
                if state.drafts[base_id].unit != base_unit
            )
            undertaking.base_editions = (*remaining, new_base_edition_id)
            undertaking.locked_references = True
            return undertaking

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "reference_amended",
            {
                "edition": edition_id,
                "new_base": new_base_edition_id,
                "accept_new_version": accept_new_version,
            },
            action,
        )
        return result.value

    # ------------------------------------------------------------------
    # 部分替换（联合申报）
    # ------------------------------------------------------------------

    def partial_replacement(
        self,
        catalog_id: str,
        edition_id: str,
        replacement_house: str,
        accepting_houses: Iterable[str],
        command_id: Optional[str] = None,
    ) -> Undertaking:
        """主编无法继续时，按计划约定申请部分替换。

        只有明确接受变更的合作方才留在共同承诺里；不接受变更的合作者
        不会被自动变成任何别册的共著单位——卷册合作名单是结构性资料，
        服务不会替它改写。
        """

        state = self._catalog(catalog_id)
        command_id = command_id or self._next_command(
            f"replace-{edition_id}"
        )
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        view = self._view(catalog_id)
        undertaking = view.undertaking_for_edition(edition_id)
        if undertaking is None or not undertaking.is_active:
            raise ScopeNotHeldError(f"卷册 {edition_id} 没有有效承接，无法操作")
        draft = state.drafts[edition_id]
        accepting = set(accepting_houses)
        unknown = accepting - set(state.houses)
        if unknown:
            raise UnknownRecordError(f"未知合作单位：{'、'.join(sorted(unknown))}")
        if replacement_house not in state.houses:
            raise UnknownRecordError(f"未知替换单位：{replacement_house}")

        proposal = self._proposal_for(state, undertaking.round_id, edition_id)
        if proposal is None or not proposal.partial_replacement:
            raise PlanRuleError(
                f"卷册 {edition_id} 的提案未约定允许部分替换"
            )
        replacement_house_obj = state.houses[replacement_house]
        unit = state.units[undertaking.unit_id]
        if unit.stage not in replacement_house_obj.stages or (
            unit.id not in replacement_house_obj.approved
        ):
            raise ConflictingCommitmentError(
                f"替换单位 {replacement_house} 不具备单元 {unit.id} 的承接资格"
            )

        def action() -> Undertaking:
            # 共同承诺只保留明确接受者；未接受者直接退出，不转挂别册。
            retained = [
                house_id
                for house_id in undertaking.houses
                if house_id in accepting or house_id == undertaking.lead_house
            ]
            new_houses = tuple(
                dict.fromkeys([replacement_house, *retained])
            )
            old_lead = undertaking.lead_house
            undertaking.lead_house = replacement_house
            undertaking.houses = new_houses
            undertaking.state = UndertakingState.CONFIRMED
            return undertaking

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "partial_replacement",
            {
                "edition": edition_id,
                "old_lead": undertaking.lead_house,
                "replacement": replacement_house,
                "accepting": sorted(accepting),
                "structural_collaborators": list(draft.collaborators),
            },
            action,
        )
        return result.value

    @staticmethod
    def _proposal_for(
        state: CatalogState, round_id: str, edition_id: str
    ) -> Optional[Proposal]:
        for proposal_id in state.round_proposals.get(round_id, []):
            proposal = state.proposals[(round_id, proposal_id)]
            if edition_id in proposal.offers:
                return proposal
        return None

    # ------------------------------------------------------------------
    # 主管批准：推进与退回待补
    # ------------------------------------------------------------------

    def advance(
        self,
        catalog_id: str,
        edition_id: str,
        command_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """主管批准修订后推进：允许继续的单元进下一阶段，不兼容范围待补。"""

        state = self._catalog(catalog_id)
        command_id = command_id or self._next_command(f"advance-{edition_id}")
        cached = self._replayed(command_id)
        if cached is not None:
            return cached
        view = self._view(catalog_id)
        undertaking = view.undertaking_for_edition(edition_id)
        if undertaking is None or not undertaking.is_active:
            raise ScopeNotHeldError(f"卷册 {edition_id} 没有有效承接，无法推进")
        can_advance = advanceable_units(undertaking)
        if not can_advance:
            raise PlanRuleError(
                f"卷册 {edition_id} 暂无有权推进的单元（未按时交样或无有效审核覆盖）"
            )
        promised = {undertaking.unit_id}
        returned = sorted(promised - set(can_advance))

        def action() -> dict[str, Any]:
            undertaking.advanced = True
            undertaking.state = UndertakingState.ADVANCED
            return {
                "undertaking": undertaking,
                "advanced_units": can_advance,
                "returned_to_backfill": tuple(returned),
            }

        result = self.ledger.run_command(
            command_id,
            catalog_id,
            "stage_advanced",
            {
                "edition": edition_id,
                "advanced_units": list(can_advance),
                "returned_to_backfill": returned,
            },
            action,
        )
        return result.value

    # ------------------------------------------------------------------
    # 查询视图
    # ------------------------------------------------------------------

    def writer_view(self, catalog_id: str, house_id: str) -> WriterView:
        """编写方：有权继续的单元、引用版次、所欠资料，一次查全。"""

        state = self._catalog(catalog_id)
        if house_id not in state.houses:
            raise UnknownRecordError(f"未知单位：{house_id}")
        view = self._view(catalog_id)

        mine = [
            item
            for item in state.undertakings.values()
            if house_id in item.houses
        ]
        can_continue: list[dict[str, Any]] = []
        referenced: dict[str, list[str]] = {}
        owed: list[dict[str, Any]] = []

        for undertaking in mine:
            units = advanceable_units(undertaking)
            can_continue.append(
                {
                    "edition": undertaking.edition_id,
                    "units": units,
                    "state": undertaking.state.value,
                    "review": undertaking.review_state.value,
                }
            )
            referenced[undertaking.edition_id] = self._resolve_references(
                state, undertaking
            )

            if not undertaking.is_active:
                continue
            if undertaking.sample_id is None:
                owed.append(
                    {
                        "edition": undertaking.edition_id,
                        "missing": "sample",
                        "detail": f"样稿未交，约定期限 {undertaking.due}",
                    }
                )
            elif not undertaking.on_time:
                owed.append(
                    {
                        "edition": undertaking.edition_id,
                        "missing": "on_time_sample",
                        "detail": "已交样但晚于约定期限",
                    }
                )
            elif undertaking.review_state is ReviewState.PENDING:
                owed.append(
                    {
                        "edition": undertaking.edition_id,
                        "missing": "review",
                        "detail": "样稿已按时交，等待审核认定有效覆盖",
                    }
                )
            elif undertaking.review_state is ReviewState.WITHDRAWN:
                owed.append(
                    {
                        "edition": undertaking.edition_id,
                        "missing": "review",
                        "detail": "审核已撤回，需要重新认定有效覆盖",
                    }
                )
            if undertaking.state is UndertakingState.NARROWED:
                promised = {undertaking.unit_id}
                gap = sorted(promised - set(undertaking.effective_coverage))
                if gap:
                    owed.append(
                        {
                            "edition": undertaking.edition_id,
                            "missing": "coverage",
                            "detail": f"有效覆盖窄于承诺，缺口单元 {'、'.join(gap)}",
                        }
                    )

        return WriterView(
            house_id=house_id,
            undertakings=mine,
            can_continue=can_continue,
            referenced_editions=referenced,
            owed_materials=owed,
        )

    @staticmethod
    def _resolve_references(
        state: CatalogState, undertaking: Undertaking
    ) -> list[str]:
        """引用版次：承接记录中的版次优先，否则回退到卷册声明。"""
        if undertaking.base_editions:
            return list(undertaking.base_editions)
        draft = state.drafts.get(undertaking.edition_id)
        return list(draft.accepted_base) if draft else []

    def office_view(self, catalog_id: str) -> OfficeView:
        """办公室：目录全景、覆盖缺口、待补池与立项演变。"""

        state = self._catalog(catalog_id)
        view = self._view(catalog_id)

        covered_units = {
            undertaking.unit_id
            for undertaking in state.undertakings.values()
            if undertaking.is_active
        }
        gaps = [
            {
                "unit": unit.id,
                "title": unit.title,
                "required": unit.required,
                "reason": (
                    "必修单元尚无有效承接"
                    if unit.required
                    else "协作单元尚无承接方"
                ),
            }
            for unit in state.units.values()
            if unit.id not in covered_units
        ]

        backfill_pool = [
            {
                "edition": undertaking.edition_id,
                "unit": undertaking.unit_id,
                "lead": undertaking.lead_house,
                "state": undertaking.state.value,
            }
            for undertaking in state.undertakings.values()
            if undertaking.state
            in (UndertakingState.RELEASED, UndertakingState.NARROWED)
        ]

        evolution = [
            {
                "seq": event.seq,
                "ts": event.ts,
                "kind": event.kind,
                "command_id": event.command_id,
                "summary": describe_event(event),
            }
            for event in self.ledger.history(catalog_id=catalog_id)
        ]

        return OfficeView(
            catalog_id=catalog_id,
            rounds=list(state.rounds.values()),
            undertakings=[
                item
                for item in sorted(
                    state.undertakings.values(),
                    key=lambda item: (item.round_id, item.edition_id),
                )
            ],
            coverage_gaps=gaps,
            backfill_pool=backfill_pool,
            impacts=list(state.impacts),
            evolution=evolution,
        )

    def history(
        self,
        catalog_id: Optional[str] = None,
        kinds: Optional[set[str]] = None,
    ) -> tuple[Event, ...]:
        return self.ledger.history(catalog_id=catalog_id, kinds=kinds)


def sample_units(state: CatalogState, edition_id: str) -> set[str]:
    """卷册样稿实际声明覆盖的单元集合。"""
    covered: set[str] = set()
    for sample in state.samples.values():
        if sample.edition == edition_id:
            covered.update(sample.units_covered)
    return covered


def describe_event(event: Event) -> str:
    """把账本事件翻译成办公室可读的立项演变说明。"""
    payload = event.payload
    kind = event.kind
    if kind == "catalog_published":
        return f"发布目录 {payload['catalog_id']}，含单元 {len(payload['units'])} 个"
    if kind == "round_opened":
        return f"开放轮次 {payload['round_id']}（学段 {payload['stage']}）"
    if kind == "round_closed":
        return f"关闭轮次 {payload['round_id']}"
    if kind == "proposal_submitted":
        return (
            f"提案 {payload['proposal_id']}（{payload['lead']}）进入轮次 "
            f"{payload['round_id']}，承接 {'、'.join(payload['offers'])}"
        )
    if kind == "undertakings_confirmed":
        return (
            f"轮次 {payload['round_id']} 确认承接 "
            f"{'、'.join(payload['editions'])}"
        )
    if kind == "sample_submitted":
        return (
            f"样稿 {payload['sample_id']} 交至 {payload['edition']}"
            f"（{payload['submitted']}，digest {payload['digest']}）"
        )
    if kind == "review_recorded":
        return (
            f"审核认定 {payload['edition']} 有效覆盖 "
            f"{'、'.join(payload['effective_coverage']) or '（空）'}"
        )
    if kind == "review_withdrawn":
        return f"{payload['edition']} 的审核结论撤回，资料与承诺保留"
    if kind == "undertaking_released":
        return (
            f"{payload['edition']}（单元 {payload['unit']}）解除承接："
            f"{payload['reason']}"
        )
    if kind == "backfill_assigned":
        downstream = "、".join(
            f"{item['downstream']}={item['kind']}" for item in payload["impacts"]
        )
        return (
            f"补选 {payload['edition']} 由 {payload['lead']} 承接单元 "
            f"{payload['unit']}；下游影响：{downstream or '无'}"
        )
    if kind == "reference_amended":
        return (
            f"{payload['edition']} 修订跨册引用至 {payload['new_base']}"
            if not payload["accept_new_version"]
            else f"{payload['edition']} 声明接受新版基础卷"
        )
    if kind == "partial_replacement":
        return (
            f"{payload['edition']} 部分替换：{payload['old_lead']} 退出，"
            f"{payload['replacement']} 接手，接受方 "
            f"{'、'.join(payload['accepting']) or '无'}"
        )
    if kind == "stage_advanced":
        return (
            f"{payload['edition']} 推进单元 "
            f"{'、'.join(payload['advanced_units'])}，退回待补 "
            f"{'、'.join(payload['returned_to_backfill']) or '无'}"
        )
    return f"{kind}: {payload}"
