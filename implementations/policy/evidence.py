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
    # 只有充分的证据与本轮首次成功检索的目录修订一致时才核验。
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
        # 核验资格或办理依据时只采纳正式政策条款。
        if (
            formal_only
            and entry_type is not PolicyEntryType.POLICY
        ):
            return False
        key = (citation.event_id, citation.document_id, citation.version, citation.clause_id, entry_type)
        text = sources.get(key, "")
        # 引用必须具备内容且在同快照的本轮回执中逐字可定位。
        if (
            not citation.excerpt.strip()
            or citation.excerpt not in text
        ):
            return False
    return True
    # endregion
