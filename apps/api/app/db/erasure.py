"""Cascading deletion for user-owned research, integrations and automation."""
from sqlalchemy import delete, or_, select

from app import jobs
from app.db import engine as _engine
from app.db.growth_models import CrmConnection, CrmSync, OrgInvite, OrgMember, ResourceShare, WebhookSubscription
from app.db.models import (
    Competitor,
    CompetitorAnalysis,
    DecisionMaker,
    IcpProfile,
    Job,
    Lead,
    LeadEnrichment,
    LeadList,
    LeadListItem,
    Organization,
    ProductIntake,
    Request,
    User,
    UserSession,
)
from app.db.models_trust import AuditLog, Suppression, UsageEvent
from app.p3.models import (
    ApiKey,
    FallbackSuppression,
    OutreachEnrollment,
    OutreachMailbox,
    OutreachMessage,
    OutreachSequence,
    ProviderKey,
    SavedSearch,
    SignalEvent,
    WatchSnapshot,
    Webhook,
    WebhookDelivery,
)
from app.teams.store import TeamError, personal_scope


async def _delete_leads(s, lead_ids: list[str]) -> None:
    if not lead_ids:
        return
    await s.execute(delete(DecisionMaker).where(DecisionMaker.lead_id.in_(lead_ids)))
    await s.execute(delete(LeadEnrichment).where(LeadEnrichment.lead_id.in_(lead_ids)))
    await s.execute(delete(LeadListItem).where(LeadListItem.lead_id.in_(lead_ids)))
    await s.execute(delete(CrmSync).where(CrmSync.lead_id.in_(lead_ids)))
    await s.execute(delete(Lead).where(Lead.id.in_(lead_ids)))


async def _delete_analyses(s, analysis_ids: list[str]) -> None:
    if not analysis_ids:
        return
    await s.execute(delete(Competitor).where(Competitor.analysis_id.in_(analysis_ids)))
    await s.execute(delete(CompetitorAnalysis).where(CompetitorAnalysis.id.in_(analysis_ids)))


async def erase_request(request_id: str) -> bool:
    """Delete a request and everything collected for it. Returns False if it did not exist."""
    request_id = str(request_id)
    async with _engine.session() as s, s.begin():
        return await _delete_requests(s, [request_id])


async def _delete_requests(s, request_ids: list[str]) -> bool:
    lead_ids = list(await s.scalars(select(Lead.id).where(Lead.request_id.in_(request_ids))))
    await _delete_leads(s, lead_ids)
    await s.execute(delete(ProductIntake).where(ProductIntake.request_id.in_(request_ids)))
    await s.execute(delete(IcpProfile).where(IcpProfile.request_id.in_(request_ids)))
    analysis_ids = list(await s.scalars(select(CompetitorAnalysis.id).where(CompetitorAnalysis.request_id.in_(request_ids))))
    await _delete_analyses(s, analysis_ids)
    await s.execute(delete(ResourceShare).where(
        ResourceShare.resource_type == "request", ResourceShare.resource_id.in_(request_ids),
    ))
    result = await s.execute(delete(Request).where(Request.id.in_(request_ids)))
    return result.rowcount > 0


async def _empty_workspaces(s, user: User) -> set[str]:
    memberships = list(await s.scalars(select(OrgMember).where(OrgMember.user_id == user.id)))
    org_ids = {m.org_id for m in memberships}
    owned = {m.org_id for m in memberships if m.role == "owner"}
    if user.org_id:
        org_ids.add(user.org_id)
    empty = set()
    for org_id in org_ids:
        roles = list(await s.scalars(select(OrgMember.role).join(User, OrgMember.user_id == User.id).where(
            OrgMember.org_id == org_id, OrgMember.user_id != user.id,
        )))
        if roles and org_id in owned and "owner" not in roles:
            raise TeamError(409, "Make another member an owner before deleting your account.")
        legacy_member = await s.scalar(select(User.id).where(User.org_id == org_id, User.id != user.id).limit(1))
        if not roles and legacy_member is None:
            empty.add(org_id)
    return empty


async def _delete_automation(s, uid: str, scopes: set[str]) -> None:
    mailbox_ids = select(OutreachMailbox.id).where(OutreachMailbox.user_id == uid)
    enrollment_ids = select(OutreachEnrollment.id).where(OutreachEnrollment.user_id == uid)
    hook_ids = select(Webhook.id).where(Webhook.user_id == uid)
    connections = select(CrmConnection.id).where(CrmConnection.scope_id.in_(scopes))
    for model, condition in (
        (OutreachMessage, or_(OutreachMessage.enrollment_id.in_(enrollment_ids),
                             OutreachMessage.mailbox_id.in_(mailbox_ids), OutreachMessage.data["user_id"].as_string() == uid)),
        (WebhookDelivery, WebhookDelivery.webhook_id.in_(hook_ids)),
        (CrmSync, CrmSync.connection_id.in_(connections)),
        (CrmConnection, CrmConnection.scope_id.in_(scopes)),
        (WebhookSubscription, WebhookSubscription.scope_id.in_(scopes)),
        (OutreachEnrollment, OutreachEnrollment.user_id == uid),
        (OutreachSequence, OutreachSequence.user_id == uid),
        (OutreachMailbox, OutreachMailbox.user_id == uid),
        (Webhook, Webhook.user_id == uid),
        (ApiKey, ApiKey.user_id == uid),
        (ProviderKey, ProviderKey.user_id == uid),
        (SavedSearch, SavedSearch.user_id == uid),
        (SignalEvent, SignalEvent.user_id == uid),
        (WatchSnapshot, WatchSnapshot.snapshot_key.startswith(f"{uid}|", autoescape=True)),
        (FallbackSuppression, FallbackSuppression.owner_id == uid),
        (Suppression, Suppression.owner_id == uid),
        (AuditLog, AuditLog.owner_id == uid),
        (UsageEvent, UsageEvent.user_id == uid),
    ):
        await s.execute(delete(model).where(condition))


async def erase_user_data(user_id: str) -> None:
    """Delete the account and its data in one transaction, preserving shared workspaces with members."""
    uid = str(user_id)
    async with _engine.session() as s, s.begin():
        user = await s.get(User, uid)
        if not user:
            return
        empty_orgs = await _empty_workspaces(s, user)
        request_ids = list(await s.scalars(select(Request.id).where(Request.user_id == uid)))
        if request_ids:
            await _delete_requests(s, request_ids)
        await _delete_leads(s, list(await s.scalars(select(Lead.id).where(Lead.user_id == uid))))
        list_ids = select(LeadList.id).where(LeadList.user_id == uid)
        await s.execute(delete(ResourceShare).where(
            ResourceShare.resource_type == "list", ResourceShare.resource_id.in_(list_ids),
        ))
        await s.execute(delete(LeadList).where(LeadList.user_id == uid))
        await _delete_analyses(s, list(await s.scalars(
            select(CompetitorAnalysis.id).where(CompetitorAnalysis.user_id == uid)
        )))
        await s.execute(delete(Competitor).where(
            Competitor.analysis_id.is_(None), Competitor.data["user_id"].as_string() == uid,
        ))
        await _delete_automation(s, uid, {personal_scope(uid), *empty_orgs})
        running = list(await s.scalars(select(Job.id).where(Job.owner_id == uid, Job.status == jobs.RUNNING)))
        await s.execute(delete(Job).where(Job.owner_id == uid))
        await s.execute(delete(OrgMember).where(or_(OrgMember.user_id == uid, OrgMember.org_id.in_(empty_orgs))))
        invite_conditions = [OrgInvite.org_id.in_(empty_orgs)]
        if user.email:
            invite_conditions.append(OrgInvite.email == user.email.lower())
        await s.execute(delete(OrgInvite).where(or_(*invite_conditions)))
        await s.execute(delete(ResourceShare).where(ResourceShare.org_id.in_(empty_orgs)))
        await s.execute(delete(Organization).where(Organization.id.in_(empty_orgs)))
        for model, field in (
            (Organization, "created_by"), (OrgMember, "invited_by"), (OrgInvite, "invited_by"),
            (ResourceShare, "shared_by"), (WebhookSubscription, "created_by"),
        ):
            for row in await s.scalars(select(model).where(model.data[field].as_string() == uid)):
                row.data = {key: value for key, value in row.data.items() if key != field}
        await s.execute(delete(UserSession).where(UserSession.user_id == uid))
        await s.delete(user)
    for job_id in running:
        jobs.cancel_active_task(job_id)
