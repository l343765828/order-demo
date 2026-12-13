"""从本轮成功的政策检索回执核验引用来源。"""

from model.policy.evidence import PolicyEvidence
from model.policy.search import PolicySearchResult
from model.policy.status import PolicyEntryType, PolicyEvidenceStatus, PolicySearchStatus


# 按同一目录修订下的实际政策条目核对引用；资格和办理仅接受正式条款。
def verify_policy_evidence(
    evidence: PolicyEvidence, results: list[PolicySearchResult], *, formal_only: bool = True,
) -> bool:

    # region 缺少充分依据或本轮目录修订时拒绝核验
    first_success = next((result for result in results if result.status is PolicySearchStatus.OK), None)
    # 以下任意条件满足时，拒绝核验证据。
    # PolicyEvidence.status 未达到充分，或本轮没有首次成功的政策回执，或其 catalog_revision 与证据不同。
    if (
        evidence.status is not PolicyEvidenceStatus.SUFFICIENT
        or first_success is None
        or first_success.catalog_revision != evidence.catalog_revision
    ):
        return False
    # endregion

    # region 按同修订的成功回执索引条目，核对引用的原文及证据用途
    sources = {
        (result.event_id, item.document_id, item.version, item.clause_id, item.entry_type): item.text
        for result in results
        if result.status is PolicySearchStatus.OK and result.catalog_revision == evidence.catalog_revision
        for item in result.candidates
    }
    for citation in evidence.citations:
        entry_type = citation.entry_type
        # 以下条件全部满足时，跳过本条候选。
        # 本轮要求正式政策，且回执的 entry_type 并非正式条款。
        if (
            formal_only
            and entry_type is not PolicyEntryType.POLICY
        ):
            return False
        key = (citation.event_id, citation.document_id, citation.version, citation.clause_id, entry_type)
        text = sources.get(key, "")
        # 以下任意条件满足时，拒绝该引用。
        # PolicyCitation.excerpt 为空白，或无法逐字定位到同快照的本轮回执正文。
        if (
            not citation.excerpt.strip()
            or citation.excerpt not in text
        ):
            return False
    return True
    # endregion
