"""按权威原件发布完整政策版本并切换目录。"""

from collections.abc import Callable
from contextlib import AbstractContextManager

from implementations.policy.backend import PolicyBackend
from implementations.policy.catalog import MySQLPolicyCatalog, PublicationConflict
from model.policy.catalog import (
    PolicyDocument, PolicyPublicationApproval, PolicyPublicationResult, PolicyWriteState,
    PublicationStatus, QualificationConfirmation,
)
from model.policy.status import PolicyEntryType, PolicySearchMode


# 强一致回读完整条目，再通过正常召回与重排确认此版本可检索。
def _verify_index(document: PolicyDocument, backend: PolicyBackend) -> None:

    # region 核对全部条目及原文，包括多余或重复的主键
    expected = sorted(document.entries, key=lambda item: item.chunk_id)
    actual = sorted(backend.read_version(document.target), key=lambda item: item.chunk_id)
    if actual != expected:
        raise ValueError('Milvus 政策版本回读与权威原件不一致')
    # endregion

    # region 以原件条目验证咨询检索以及文档适用的正式条款检索
    probes = [(PolicySearchMode.CONSULTATION, document.entries[0])]
    formal_probe = next((entry for entry in document.entries if entry.entry_type is PolicyEntryType.POLICY), None)
    if formal_probe is not None:
        probes.append((PolicySearchMode.FORMAL, formal_probe))
    for mode, probe in probes:
        query = probe.text.split('\n', 1)[0]
        candidates = backend.recall(backend.embed(query), mode, [document.target])
        if not candidates:
            raise ValueError('政策版本未通过检索验证')
        ranked = backend.rerank(query, candidates)
        if not ranked:
            raise ValueError('政策版本未通过重排验证')
    # endregion


# 保存资格确认，发布并切换一个文档版本；同版本执行和历史核对共享互斥锁。
def publish_policy(document: PolicyDocument, *, publisher: str, qualification: QualificationConfirmation,
                   catalog: MySQLPolicyCatalog, open_backend: Callable[[], AbstractContextManager[PolicyBackend]],
                   confirm_write_ended: bool = False) -> PolicyPublicationResult:

    # region 在版本锁内核对发布资格、写入索引并切换目录
    approval = PolicyPublicationApproval(source_digest=document.source_digest, publisher=publisher,
                                         qualification=qualification)
    with catalog.lock_version(document.target) as attempt:

        # region 读取发布基准和版本记录，优先核对曾经生效的版本
        active_version = attempt.active_version()
        previous = attempt.release()
        # 以下条件全部满足时，核对已生效版本是否为原样重发。
        # 发布目录存在 previous，且 previous.activated_revision 已登记。
        if (
            previous is not None
            and previous.activated_revision is not None
        ):

            # region 确认为原版本重发时返回历史修订，源或资格确认不同则拒绝重发
            # 以下任意条件满足时，要求改用新版本。
            # 原件摘要与 previous.source_digest 不同，或本次资格声明与 previous.qualification 不同。
            if (
                previous.source_digest != document.source_digest
                or previous.qualification is not qualification
            ):
                raise ValueError('该政策版本曾经生效，请以新版本发布改动')
            return PolicyPublicationResult(status=PublicationStatus.ALREADY_ACTIVATED, target=document.target,
                                           catalog_revision=previous.activated_revision, entry_count=len(document.entries))
            # endregion

        # 以下条件全部满足时，保持待核对状态。
        # 历史发布记录存在，其 write_state 为待确认，且维护者没有提供 confirm_write_ended。
        if (
            previous is not None
            and previous.write_state is PolicyWriteState.PENDING
            and not confirm_write_ended
        ):

            # region 写入仍待确认时保留现状，等待维护者核对
            raise ValueError('请确认上次发布进程已停止且 Milvus 写入已结束，再使用 --confirm-write-ended')
            # endregion

        # endregion

        # region 保存改变资格的版本，但在同版本规则就绪前停止发布
        write_state = previous.write_state if previous else PolicyWriteState.NOT_STARTED
        if qualification is QualificationConfirmation.CHANGED:
            confirmed_state = PolicyWriteState.FINISHED if write_state is PolicyWriteState.PENDING else write_state
            attempt.record_attempt(approval, write_state=confirmed_state)
            raise ValueError('改变资格的版本须等待同版本结构化规则，目前未生效')
        # 以下条件全部满足时，拒绝继续发布。
        # 历史发布记录存在，其 qualification 已声明资格改变，且 source_digest 与本次原件相同。
        if (
            previous is not None
            and previous.qualification is QualificationConfirmation.CHANGED
            and previous.source_digest == document.source_digest
        ):
            raise ValueError('该原件已声明改变资格，须等待同版本结构化规则')
        # endregion

        # region 拒绝未登记的向量并发布当前版本的完整索引
        with open_backend() as backend:
            backend.create_collection()
            # 以下条件全部满足时，拒绝写入本版本。
            # 目录 write_state 为尚未写入，且 Milvus 查到本版本条目。
            if (
                write_state is PolicyWriteState.NOT_STARTED
                and backend.has_entries(document.target)
            ):

                # region 未登记条目存在时终止本次发布
                raise ValueError('存在缺少发布记录的政策条目，须核对来源后再发布')
                # endregion

            attempt.record_attempt(approval, write_state=PolicyWriteState.PENDING)
            backend.clear_version(document.target)
            backend.publish(document.entries)
            attempt.finish_write()
            _verify_index(document, backend)
        # endregion

        # region 向量通过验证后提交切换，异常回执由下一次命令先查询历史
        try:
            revision = attempt.activate(active_version)
        except PublicationConflict:
            raise
        except Exception:
            raise ValueError('政策切换回执未确认，请用同一发布命令先核对发布记录') from None
        return PolicyPublicationResult(status=PublicationStatus.ACTIVATED, target=document.target,
                                       catalog_revision=revision, entry_count=len(document.entries))
        # endregion

    # endregion
