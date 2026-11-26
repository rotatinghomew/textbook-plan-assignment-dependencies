"""交接规则引擎（无状态）。

引擎只负责"按资料和当前承诺判定规则"，不直接修改状态；服务层在动作被
引擎接受后再写入事件账本。引擎的输入是一个 :class:`CatalogView`，
由服务层从内存状态组装。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from .enums import ImpactKind, ReasonCode, UndertakingState
from .exceptions import (
    ConflictingCommitmentError,
    ScopeNotHeldError,
)
from .models import Draft, House, Proposal, Undertaking, Unit


@dataclass
class CatalogView:
    """规则引擎对某一课程目录当前状态的只读视图。"""

    catalog_id: str
    units: dict[str, Unit]
    houses: dict[str, House]
    drafts: dict[str, Draft]
    proposals: dict[str, Proposal]
    undertakings: dict[tuple[str, str], Undertaking]
    round_proposals: dict[str, list[str]]
    """轮次编号 -> 该轮已提交提案编号列表。"""

    # -- 承接查询 -----------------------------------------------------

    def active_for_unit(self, unit_id: str) -> list[Undertaking]:
        return [
            item
            for item in self.undertakings.values()
            if item.unit_id == unit_id and item.is_active
        ]

    def holder_of_exclusive(self, unit_id: str) -> Optional[Undertaking]:
        unit = self.units[unit_id]
        if unit.allows_collaboration:
            return None
        active = self.active_for_unit(unit_id)
        return active[0] if active else None

    def undertaking(self, round_id: str, edition_id: str) -> Optional[Undertaking]:
        return self.undertakings.get((round_id, edition_id))

    def undertaking_for_edition(self, edition_id: str) -> Optional[Undertaking]:
        for item in self.undertakings.values():
            if item.edition_id == edition_id and item.is_active:
                return item
        return None

    def round_offers(self, round_id: str) -> list[tuple[str, str]]:
        """该轮所有提案中的 ``(提案编号, 卷册版次)``。"""
        result: list[tuple[str, str]] = []
        for proposal_id in self.round_proposals.get(round_id, []):
            proposal = self.proposals[proposal_id]
            for edition_id in proposal.offers:
                result.append((proposal_id, edition_id))
        return result

    def in_round_candidates(self, round_id: str, unit_id: str) -> list[str]:
        """本轮提案中可覆盖某单元的卷册版次（不判断是否已确认）。"""
        editions = []
        for _, edition_id in self.round_offers(round_id):
            if self.drafts[edition_id].unit == unit_id:
                editions.append(edition_id)
        return editions


# -- 承接资格 -------------------------------------------------------------


def eligibility_violations(house: House, unit: Unit) -> list[str]:
    """单位承接某单元的资格：适用学段与已批准责任范围都要满足。"""
    violations: list[str] = []
    if unit.stage not in house.stages:
        violations.append(
            f"单位 {house.id} 不具备学段 {unit.stage} 的适用资格"
        )
    if unit.id not in house.approved:
        violations.append(f"单位 {house.id} 的责任范围未覆盖单元 {unit.id}")
    return violations


def involved_houses(draft: Draft, lead: str) -> tuple[str, ...]:
    """承接该版次涉及的全部单位：牵头方加共同承诺合作方。"""
    houses = [lead]
    for collaborator in draft.collaborators:
        if collaborator not in houses:
            houses.append(collaborator)
    return tuple(houses)


# -- 依赖解析 -------------------------------------------------------------


def base_requirements(draft: Draft, drafts: dict[str, Draft]) -> dict[str, list[str]]:
    """把声明的基础卷按依赖单元分组：每个单元接受其中任一版次。"""
    grouped: dict[str, list[str]] = {}
    for base_id in draft.accepted_base:
        base_unit = drafts[base_id].unit
        grouped.setdefault(base_unit, []).append(base_id)
    return grouped


def _satisfied_by_active(
    view: CatalogView, accepted_editions: Iterable[str]
) -> Optional[Undertaking]:
    for edition_id in accepted_editions:
        undertaking = view.undertaking_for_edition(edition_id)
        if undertaking is not None:
            return undertaking
    return None


def resolve_dependencies(
    view: CatalogView,
    edition_id: str,
    round_id: str,
    batch_editions: frozenset[str],
) -> tuple[list[str], list[str]]:
    """解析一部卷册的基础卷依赖。

    返回 ``(missing, unpaired)``：

    * ``missing``：本轮没有任何候选可以提供的依赖单元（只能等待）；
    * ``unpaired``：本轮有候选、但必须与本提案搭配确认的基础卷版次。
    """

    draft = view.drafts[edition_id]
    missing: list[str] = []
    unpaired: list[str] = []

    for unit_id, accepted in base_requirements(draft, view.drafts).items():
        active = _satisfied_by_active(view, accepted)
        if active is not None:
            continue
        if any(edition in batch_editions for edition in accepted):
            # 同批确认即可闭合，记为需要搭配。
            unpaired.extend(
                edition for edition in accepted if edition in batch_editions
            )
            continue
        candidates = [
            candidate
            for candidate in view.in_round_candidates(round_id, unit_id)
            if candidate in accepted
        ]
        if candidates:
            unpaired.extend(candidates)
        else:
            missing.append(unit_id)

    return missing, unpaired


# -- 提案评估 -------------------------------------------------------------


def _exclusivity_conflicts(
    view: CatalogView, round_id: str
) -> dict[str, list[str]]:
    """本轮提案内部，同一排他单元上不同单位的互斥卷册。"""
    seen: dict[str, list[str]] = {}
    conflicts: dict[str, list[str]] = {}
    for proposal_id, edition_id in view.round_offers(round_id):
        unit_id = view.drafts[edition_id].unit
        if view.units[unit_id].allows_collaboration:
            continue
        seen.setdefault(unit_id, []).append(edition_id)

    for unit_id, editions in seen.items():
        houses_per_edition = {
            edition_id: {
                view.proposals[pid].lead
                for pid, ed in view.round_offers(round_id)
                if ed == edition_id
            }
            for edition_id in editions
        }
        distinct_houses = set().union(*houses_per_edition.values())
        if len(editions) > 1 and len(distinct_houses) > 1:
            for edition_id in editions:
                conflicts.setdefault(edition_id, []).extend(
                    other for other in editions if other != edition_id
                )
    return conflicts


def evaluate_round(view: CatalogView, round_id: str) -> list:
    """对一轮内所有已提交提案逐卷册给出 :class:`~textbook_plan.models.Decision`。"""
    from .models import Decision

    conflicts = _exclusivity_conflicts(view, round_id)
    decisions: list[Decision] = []
    batch = frozenset(edition for _, edition in view.round_offers(round_id))

    for proposal_id, edition_id in view.round_offers(round_id):
        proposal = view.proposals[proposal_id]
        draft = view.drafts[edition_id]
        unit = view.units[draft.unit]

        # 1. 承接资格：牵头方与共同承诺方都要满足学段与责任范围。
        bad_houses = []
        for house_id in involved_houses(draft, proposal.lead):
            violations = eligibility_violations(view.houses[house_id], unit)
            if violations:
                bad_houses.append(house_id)
        if bad_houses:
            decisions.append(
                Decision(
                    proposal_id=proposal_id,
                    edition_id=edition_id,
                    unit_id=unit.id,
                    reason=ReasonCode.RESUBMIT_ELSEWHERE,
                    detail=(
                        f"单位 {'、'.join(bad_houses)} 不具备单元 {unit.id} "
                        f"（{unit.title}）的承接资格，可改投合格组合"
                    ),
                )
            )
            continue

        # 2. 既有排他承接未解除：后补合格候选不能取代。
        holder = view.holder_of_exclusive(unit.id)
        if holder is not None and holder.edition_id != edition_id:
            decisions.append(
                Decision(
                    proposal_id=proposal_id,
                    edition_id=edition_id,
                    unit_id=unit.id,
                    reason=ReasonCode.RESUBMIT_ELSEWHERE,
                    detail=(
                        f"单元 {unit.id} 已由 {holder.edition_id} "
                        f"（{holder.lead_house}）承接且未解除，不能重复占用"
                    ),
                )
            )
            continue

        # 3. 同轮排他冲突：同一必修单元的不同版次不能同时立项。
        if edition_id in conflicts:
            decisions.append(
                Decision(
                    proposal_id=proposal_id,
                    edition_id=edition_id,
                    unit_id=unit.id,
                    reason=ReasonCode.RESUBMIT_ELSEWHERE,
                    detail=(
                        f"与同轮 {'、'.join(sorted(set(conflicts[edition_id])))} "
                        f"在排他单元 {unit.id} 上重叠，须改投其中一个组合"
                    ),
                    blocking_missing=tuple(sorted(set(conflicts[edition_id]))),
                )
            )
            continue

        # 4. 联合申报的共同承诺：合作方未在同批确认时需要搭配。
        joint_missing = [
            house_id
            for house_id in draft.collaborators
            if not _house_confirms_edition(view, round_id, house_id, edition_id)
        ]

        # 5. 基础卷依赖：区分"只能等待"与"需要搭配"。
        missing, unpaired = resolve_dependencies(view, edition_id, round_id, batch)
        if missing:
            decisions.append(
                Decision(
                    proposal_id=proposal_id,
                    edition_id=edition_id,
                    unit_id=unit.id,
                    reason=ReasonCode.WAIT,
                    detail=(
                        f"依赖单元 {'、'.join(missing)} 本轮无合格基础卷可提供，"
                        f"只能等待后续轮次"
                    ),
                    blocking_missing=tuple(missing),
                )
            )
            continue

        pairing = sorted(set(unpaired))
        if joint_missing or pairing:
            decisions.append(
                Decision(
                    proposal_id=proposal_id,
                    edition_id=edition_id,
                    unit_id=unit.id,
                    reason=ReasonCode.NEEDS_PAIRING,
                    detail=(
                        f"需与共同承诺方 {'、'.join(joint_missing) or '（已齐）'} "
                        f"及基础卷 {'、'.join(pairing) or '（已齐）'} 同轮搭配确认"
                    ),
                    blocking_missing=tuple(joint_missing + pairing),
                )
            )
            continue

        decisions.append(
            Decision(
                proposal_id=proposal_id,
                edition_id=edition_id,
                unit_id=unit.id,
                reason=ReasonCode.READY,
                detail="资格、排他与依赖均满足，可同轮确认承接",
            )
        )

    return decisions


def _house_confirms_edition(
    view: CatalogView, round_id: str, house_id: str, edition_id: str
) -> bool:
    """合作单位是否通过自己在同轮的提案承接同一卷册版次。

    多个单位报同一稿号不会自动组成联合承接，必须各自有与提案一致的确认。
    """
    for proposal_id in view.round_proposals.get(round_id, []):
        proposal = view.proposals[proposal_id]
        if proposal.lead == house_id and edition_id in proposal.offers:
            return True
    # 已有有效承接也算承诺持续有效。
    active = view.undertaking_for_edition(edition_id)
    return active is not None and house_id in active.houses


# -- 批量确认校验 ----------------------------------------------------------


def validate_confirmation_batch(
    view: CatalogView, round_id: str, proposal_ids: Iterable[str]
) -> list[Draft]:
    """校验一组提案能否原子地同时成立，返回待确认卷册（去重）。

    任何一项不满足都抛出异常，且异常文本指出真正欠缺的范围，
    避免分别发出互相冲突的交接承诺。
    """

    proposal_ids = list(proposal_ids)
    editions: list[str] = []
    for proposal_id in proposal_ids:
        proposal = view.proposals[proposal_id]
        for edition_id in proposal.offers:
            if edition_id not in editions:
                editions.append(edition_id)
    batch = frozenset(editions)

    # 1. 资格校验。
    batch_units: dict[str, str] = {}
    for edition_id in editions:
        draft = view.drafts[edition_id]
        unit = view.units[draft.unit]
        proposal = _proposal_of(view, proposal_ids, edition_id)

        for house_id in involved_houses(draft, proposal.lead):
            violations = eligibility_violations(view.houses[house_id], unit)
            if violations:
                raise ConflictingCommitmentError(
                    f"卷册 {edition_id} 的承接单位 {house_id} 资格不足："
                    f"{'；'.join(violations)}"
                )

    # 2. 联合申报：每个合作方都必须在本批有同稿号提案，或已有有效承接。
    #    先于排他检查，保证"共同承诺不齐"时报出的是真正欠缺的合作方。
    for edition_id in editions:
        draft = view.drafts[edition_id]
        for house_id in draft.collaborators:
            if not _house_confirms_edition(view, round_id, house_id, edition_id):
                raise ConflictingCommitmentError(
                    f"卷册 {edition_id} 是联合承接，合作单位 {house_id} "
                    f"未在同批给出共同承诺，不能由牵头方单独承接"
                )

    # 3. 排他范围：既有承接未解除不得重复立项；同批内部不得重叠。
    for edition_id in editions:
        draft = view.drafts[edition_id]
        unit = view.units[draft.unit]
        if not unit.allows_collaboration:
            holder = view.holder_of_exclusive(unit.id)
            if holder is not None and holder.edition_id != edition_id:
                raise ConflictingCommitmentError(
                    f"单元 {unit.id} 已有有效承接 {holder.edition_id}"
                    f"（{holder.lead_house}），未解除前不得重复立项"
                )
            if unit.id in batch_units and batch_units[unit.id] != edition_id:
                raise ConflictingCommitmentError(
                    f"排他单元 {unit.id} 在本批中同时出现 "
                    f"{batch_units[unit.id]} 与 {edition_id}，承接互相重叠"
                )
            batch_units[unit.id] = edition_id

    # 4. 依赖闭合：每个依赖单元都由既有承接或本批卷册提供。
    missing_scopes: list[str] = []
    for edition_id in editions:
        draft = view.drafts[edition_id]
        for unit_id, accepted in base_requirements(draft, view.drafts).items():
            if _satisfied_by_active(view, accepted) is not None:
                continue
            if any(edition in batch for edition in accepted):
                continue
            missing_scopes.append(f"{edition_id} 欠缺基础单元 {unit_id}")
    if missing_scopes:
        raise ConflictingCommitmentError(
            "相互依赖的承接不能同时成立，真正欠缺的范围："
            + "；".join(sorted(set(missing_scopes)))
        )

    return [view.drafts[edition_id] for edition_id in editions]


def _proposal_of(
    view: CatalogView, proposal_ids: list[str], edition_id: str
) -> Proposal:
    for proposal_id in proposal_ids:
        proposal = view.proposals[proposal_id]
        if edition_id in proposal.offers:
            return proposal
    raise ScopeNotHeldError(f"卷册 {edition_id} 不在待确认提案中")


# -- 改派影响传播 ----------------------------------------------------------


def compute_impacts(
    view: CatalogView, replaced_unit: str, new_edition_id: str
) -> list:
    """基础卷改派后，对所有已锁定跨册引用的下游承接做定点传播判定。"""
    from .models import Impact

    impacted: dict[str, Impact] = {}
    # 反向边：基础卷版次 -> 直接依赖它的卷册版次。
    reverse: dict[str, list[str]] = {}
    for draft in view.drafts.values():
        for base_id in draft.accepted_base:
            reverse.setdefault(base_id, []).append(draft.id)

    def classify(edition_id: str, inherited: ImpactKind) -> ImpactKind:
        draft = view.drafts[edition_id]
        accepted = base_requirements(draft, view.drafts).get(replaced_unit, [])
        undertaking = view.undertaking_for_edition(edition_id)

        if not accepted:
            # 不直接依赖该单元，等级只取决于上游传播。
            kind = inherited
        elif new_edition_id in accepted:
            kind = ImpactKind.CONTINUE
        elif undertaking is not None and not undertaking.locked_references:
            # 未锁定跨册引用：仍可接受新版基础卷，安排继续、引用待办公室更新。
            kind = ImpactKind.CONTINUE
        elif _any_available(view, accepted):
            # 接受名单中仍有有效承接版次：修订引用即可，安排待更改。
            kind = ImpactKind.PENDING_CHANGE
        else:
            # 名单中的其他版次均无有效承接，锁定引用无法如期切换：不能兼容。
            kind = ImpactKind.INCOMPATIBLE

        return max(kind, inherited, key=_impact_rank)

    # 从新版基础卷的同单元旧版次反向追踪（被替换的是整个单元的供给）。
    seeds = [
        draft_id
        for draft_id, draft in view.drafts.items()
        if draft.unit == replaced_unit
    ]
    queue: list[tuple[str, ImpactKind]] = [
        (seed, ImpactKind.CONTINUE if seed == new_edition_id else ImpactKind.PENDING_CHANGE)
        for seed in seeds
    ]
    seen: dict[str, ImpactKind] = {}

    while queue:
        current, inherited = queue.pop(0)
        kind = classify(current, inherited)
        if seen.get(current) == kind and current in impacted:
            continue
        seen[current] = kind

        undertaking = view.undertaking_for_edition(current)
        if undertaking is not None and current != new_edition_id:
            draft = view.drafts[current]
            impacted[current] = Impact(
                downstream_edition=current,
                downstream_unit=draft.unit,
                downstream_house=undertaking.lead_house,
                kind=kind,
                detail=_impact_detail(kind, replaced_unit, new_edition_id, current),
            )

        for downstream in reverse.get(current, []):
            queue.append((downstream, kind))

    return sorted(impacted.values(), key=lambda item: item.downstream_edition)


def _impact_rank(kind: ImpactKind) -> int:
    return {
        ImpactKind.CONTINUE: 0,
        ImpactKind.PENDING_CHANGE: 1,
        ImpactKind.INCOMPATIBLE: 2,
    }[kind]


def _any_available(view: CatalogView, accepted_editions: list[str]) -> bool:
    for edition_id in accepted_editions:
        if view.undertaking_for_edition(edition_id) is not None:
            return True
    return False


def _any_candidate(view: CatalogView, accepted_editions: list[str]) -> bool:
    """接受名单中的版次是否仍是目录内可被承接的真实卷册。"""
    return all(edition_id in view.drafts for edition_id in accepted_editions)


def _impact_detail(
    kind: ImpactKind, replaced_unit: str, new_edition_id: str, edition_id: str
) -> str:
    if kind is ImpactKind.CONTINUE:
        return (
            f"{edition_id} 的引用安排可继续：新版基础卷 {new_edition_id}"
            f"（单元 {replaced_unit}）在其接受范围内"
        )
    if kind is ImpactKind.PENDING_CHANGE:
        return (
            f"{edition_id} 已锁定旧版引用，须更改到 {new_edition_id} "
            f"或其他有效版次后才能继续"
        )
    return (
        f"{edition_id} 无法与新版基础卷 {new_edition_id} 如期兼容，"
        f"且无其他有效版次，放回待补计划"
    )


# -- 阶段推进判定 ----------------------------------------------------------


def advanceable_units(undertaking: Undertaking) -> tuple[str, ...]:
    """一份承接当前有权进入下一阶段的单元。

    按时交样是前提；审核认定的有效覆盖窄于承诺时，只有有效覆盖内的
    单元可以推进，其余范围回到待补计划。晚交样不产生任何可推进单元。
    """
    if undertaking.state in (UndertakingState.RELEASED, UndertakingState.WITHDRAWN):
        return ()
    if not undertaking.on_time:
        return ()
    if undertaking.review_state.value == "effective":
        return tuple(unit_id for unit_id in undertaking.effective_coverage)
    return (undertaking.unit_id,)
    return undertaking
