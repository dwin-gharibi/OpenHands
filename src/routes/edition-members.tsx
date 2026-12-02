import { useId, useState } from "react";
import { Navigate } from "react-router";
import { useTranslation } from "react-i18next";
import { I18nKey } from "#/i18n/declaration";
import {
  EDITION_ORG_ROLES,
  EDITION_PERMISSIONS,
  type EditionActiveOrg,
  type EditionInvitation,
  type EditionMember,
  type EditionMemberPatch,
  type EditionMemberStatus,
  type EditionOrgRole,
} from "#/api/edition/edition.types";
import { useEditionCapabilities } from "#/hooks/query/use-edition-capabilities";
import { useEditionMe } from "#/hooks/query/use-edition-me";
import { useEditionMembers } from "#/hooks/query/use-edition-members";
import { useEditionInvitations } from "#/hooks/query/use-edition-invitations";
import { useEditionUpdateMember } from "#/hooks/mutation/use-edition-update-member";
import { useEditionRemoveMember } from "#/hooks/mutation/use-edition-remove-member";
import { useEditionCreateInvitation } from "#/hooks/mutation/use-edition-create-invitation";
import { useEditionRevokeInvitation } from "#/hooks/mutation/use-edition-revoke-invitation";
import { getEditionErrorMessage } from "#/components/features/edition/edition-error-message";
import { EditionOneTimeSecret } from "#/components/features/edition/edition-one-time-secret";
import { BrandButton } from "#/components/features/settings/brand-button";
import { SettingsInput } from "#/components/features/settings/settings-input";
import { ConfirmationModal } from "#/components/shared/modals/confirmation-modal";
import {
  EDITION_PAGE_FALLBACK_PATH,
  EditionPageAlert,
  EditionPageLoading,
} from "#/components/features/edition/edition-page-states";
import { Typography } from "#/ui/typography";
import { formControlFieldClassName } from "#/utils/form-control-classes";
import { formatEventTimestamp } from "#/utils/format-event-timestamp";
import {
  settingsListContainerClassName,
  settingsListIconActionButtonClassName,
  settingsListTableCellClassName,
  settingsListTableHeadClassName,
  settingsListTableHeaderCellClassName,
  settingsListTableRowClassName,
} from "#/utils/settings-list-classes";
import { cn } from "#/utils/utils";

export const handle = { hideTitle: true };

const ROLE_LABELS: Record<EditionOrgRole, I18nKey> = {
  owner: I18nKey.EDITION$ROLE_OWNER,
  admin: I18nKey.EDITION$ROLE_ADMIN,
  member: I18nKey.EDITION$ROLE_MEMBER,
};

const STATUS_LABELS: Record<EditionMemberStatus, I18nKey> = {
  active: I18nKey.EDITION$STATUS_ACTIVE,
  suspended: I18nKey.EDITION$STATUS_SUSPENDED,
};

const rowActionClassName = cn(settingsListIconActionButtonClassName, "px-2");

function InviteForm({
  roles,
  isPending,
  error,
  onSubmit,
  onCancel,
}: {
  roles: readonly EditionOrgRole[];
  isPending: boolean;
  error: string | null;
  onSubmit: (email: string, role: EditionOrgRole) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation("openhands");
  const roleId = useId();
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<EditionOrgRole>("member");

  return (
    <form
      aria-label={t(I18nKey.EDITION$INVITE)}
      className="flex flex-col gap-4 rounded-lg border border-border p-4"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit(email.trim(), role);
      }}
    >
      <SettingsInput
        testId="edition-invite-email"
        label={t(I18nKey.EDITION$EMAIL)}
        type="email"
        value={email}
        onChange={setEmail}
        required
      />
      <div className="flex flex-col gap-2.5">
        <label htmlFor={roleId} className="text-sm">
          {t(I18nKey.EDITION$ROLE)}
        </label>
        <select
          id={roleId}
          value={role}
          onChange={(event) => setRole(event.target.value as EditionOrgRole)}
          className={formControlFieldClassName}
        >
          {roles.map((option) => (
            <option key={option} value={option}>
              {t(ROLE_LABELS[option])}
            </option>
          ))}
        </select>
      </div>
      {error ? <EditionPageAlert>{error}</EditionPageAlert> : null}
      <div className="flex gap-2">
        <BrandButton
          type="submit"
          variant="primary"
          isDisabled={isPending || !email.trim()}
        >
          {t(I18nKey.EDITION$CREATE_INVITE_LINK)}
        </BrandButton>
        <BrandButton type="button" variant="secondary" onClick={onCancel}>
          {t(I18nKey.BUTTON$CANCEL)}
        </BrandButton>
      </div>
    </form>
  );
}

function MemberRow({
  member,
  isYou,
  roles,
  editable,
  showActions,
  pendingPatch,
  onUpdate,
  onRemove,
}: {
  member: EditionMember;
  isYou: boolean;
  roles: readonly EditionOrgRole[];
  editable: boolean;
  showActions: boolean;
  /** The change in flight for this member, shown until the list is fresh. */
  pendingPatch: EditionMemberPatch | undefined;
  onUpdate: (patch: EditionMemberPatch) => void;
  onRemove: () => void;
}) {
  const { t } = useTranslation("openhands");
  const role = pendingPatch?.role ?? member.role;
  const status = pendingPatch?.status ?? member.status;
  const isSuspended = status === "suspended";

  return (
    <tr className={settingsListTableRowClassName}>
      <td className={cn(settingsListTableCellClassName, "py-2")}>
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex min-w-0 flex-col">
            {member.display_name ? (
              <span className="truncate text-contrast">
                {member.display_name}
              </span>
            ) : null}
            <span
              className={cn(
                "truncate",
                member.display_name ? "text-xs text-muted" : "text-contrast",
              )}
            >
              {member.email}
            </span>
          </div>
          {isYou ? (
            <span className="shrink-0 rounded-sm border border-border px-1.5 text-xs text-muted">
              {t(I18nKey.EDITION$YOU)}
            </span>
          ) : null}
        </div>
      </td>
      <td className={settingsListTableCellClassName}>
        {editable ? (
          <select
            aria-label={t(I18nKey.EDITION$ROLE_FOR, { email: member.email })}
            value={role}
            disabled={pendingPatch !== undefined}
            onChange={(event) =>
              onUpdate({ role: event.target.value as EditionOrgRole })
            }
            className={formControlFieldClassName}
          >
            {roles.map((option) => (
              <option key={option} value={option}>
                {t(ROLE_LABELS[option])}
              </option>
            ))}
          </select>
        ) : (
          t(ROLE_LABELS[member.role])
        )}
      </td>
      <td className={cn(settingsListTableCellClassName, "text-muted")}>
        {t(STATUS_LABELS[status])}
      </td>
      {showActions ? (
        <td className={settingsListTableCellClassName}>
          {editable ? (
            <div className="flex items-center justify-end gap-0.5">
              <button
                type="button"
                disabled={pendingPatch !== undefined}
                aria-label={t(
                  isSuspended
                    ? I18nKey.EDITION$REACTIVATE_MEMBER
                    : I18nKey.EDITION$SUSPEND_MEMBER,
                  { email: member.email },
                )}
                onClick={() =>
                  onUpdate({ status: isSuspended ? "active" : "suspended" })
                }
                className={rowActionClassName}
              >
                {t(
                  isSuspended
                    ? I18nKey.EDITION$REACTIVATE
                    : I18nKey.EDITION$SUSPEND,
                )}
              </button>
              <button
                type="button"
                aria-label={t(I18nKey.EDITION$REMOVE_MEMBER, {
                  email: member.email,
                })}
                onClick={onRemove}
                className={rowActionClassName}
              >
                {t(I18nKey.COMMON$REMOVE)}
              </button>
            </div>
          ) : null}
        </td>
      ) : null}
    </tr>
  );
}

function InvitationsSection({
  invitations,
  canRevoke,
  onRevoke,
}: {
  invitations: ReturnType<typeof useEditionInvitations>;
  canRevoke: (invitation: EditionInvitation) => boolean;
  onRevoke: (invitation: EditionInvitation) => void;
}) {
  const { t, i18n } = useTranslation("openhands");
  const title = t(I18nKey.EDITION$PENDING_INVITATIONS);

  let content: React.ReactNode;
  if (invitations.isPending) content = <EditionPageLoading />;
  else if (invitations.isError)
    content = (
      <EditionPageAlert>
        {t(I18nKey.EDITION$INVITATIONS_LOAD_FAILED)}
      </EditionPageAlert>
    );
  else if (invitations.data.length === 0)
    content = (
      <p className="text-sm text-muted">
        {t(I18nKey.EDITION$NO_PENDING_INVITATIONS)}
      </p>
    );
  else
    content = (
      <div className={settingsListContainerClassName}>
        <table aria-label={title} className="w-full table-fixed">
          <thead className={settingsListTableHeadClassName}>
            <tr>
              <th className={cn(settingsListTableHeaderCellClassName, "w-2/5")}>
                {t(I18nKey.EDITION$EMAIL)}
              </th>
              <th className={cn(settingsListTableHeaderCellClassName, "w-1/5")}>
                {t(I18nKey.EDITION$ROLE)}
              </th>
              <th className={cn(settingsListTableHeaderCellClassName, "w-1/4")}>
                {t(I18nKey.EDITION$EXPIRES)}
              </th>
              <th className={settingsListTableHeaderCellClassName}>
                <span className="sr-only">{t(I18nKey.SETTINGS$ACTIONS)}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {invitations.data.map((invitation) => (
              <tr key={invitation.id} className={settingsListTableRowClassName}>
                <td
                  className={cn(
                    settingsListTableCellClassName,
                    "truncate text-contrast",
                  )}
                >
                  {invitation.email}
                </td>
                <td className={settingsListTableCellClassName}>
                  {t(ROLE_LABELS[invitation.role])}
                </td>
                <td
                  className={cn(settingsListTableCellClassName, "text-muted")}
                >
                  {formatEventTimestamp(invitation.expires_at, i18n.language) ??
                    invitation.expires_at}
                </td>
                <td
                  className={cn(settingsListTableCellClassName, "text-right")}
                >
                  {canRevoke(invitation) ? (
                    <button
                      type="button"
                      aria-label={t(I18nKey.EDITION$REVOKE_INVITATION, {
                        email: invitation.email,
                      })}
                      onClick={() => onRevoke(invitation)}
                      className={rowActionClassName}
                    >
                      {t(I18nKey.EDITION$REVOKE)}
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );

  return (
    <section aria-label={title} className="flex flex-col gap-3">
      <Typography.H3>{title}</Typography.H3>
      {content}
    </section>
  );
}

function MembersPanel({
  org,
  userId,
}: {
  org: EditionActiveOrg;
  userId: string;
}) {
  const { t } = useTranslation("openhands");
  const canManage = org.permissions.includes(
    EDITION_PERMISSIONS.MEMBERS_MANAGE,
  );
  const canManageOwners = org.permissions.includes(
    EDITION_PERMISSIONS.MEMBERS_MANAGE_OWNERS,
  );
  // Only people who may manage owners can grant, change or revoke ownership.
  const assignableRoles = EDITION_ORG_ROLES.filter(
    (role) => role !== "owner" || canManageOwners,
  );
  const touchesOwnership = (role: EditionOrgRole) =>
    role === "owner" && !canManageOwners;

  const members = useEditionMembers(org.id);
  const invitations = useEditionInvitations(org.id, { enabled: canManage });
  const updateMember = useEditionUpdateMember();
  const removeMember = useEditionRemoveMember();
  const createInvitation = useEditionCreateInvitation();
  const revokeInvitation = useEditionRevokeInvitation();

  const [isInviting, setIsInviting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [memberToRemove, setMemberToRemove] = useState<EditionMember | null>(
    null,
  );
  const [invitationToRevoke, setInvitationToRevoke] =
    useState<EditionInvitation | null>(null);

  const lastOwnerMessages = { conflict: I18nKey.EDITION$ERROR_LAST_OWNER };
  const reportError = (error: unknown) =>
    setActionError(getEditionErrorMessage(error, t, lastOwnerMessages));

  const handleUpdate = (member: EditionMember, patch: EditionMemberPatch) => {
    setActionError(null);
    updateMember.mutate(
      { orgId: org.id, userId: member.user_id, patch },
      { onError: reportError },
    );
  };

  const handleRemove = () => {
    if (!memberToRemove) return;
    setActionError(null);
    removeMember.mutate(
      { orgId: org.id, userId: memberToRemove.user_id },
      { onError: reportError, onSettled: () => setMemberToRemove(null) },
    );
  };

  const handleRevoke = () => {
    if (!invitationToRevoke) return;
    setActionError(null);
    revokeInvitation.mutate(
      { orgId: org.id, invitationId: invitationToRevoke.id },
      {
        onError: (error) => setActionError(getEditionErrorMessage(error, t)),
        onSettled: () => setInvitationToRevoke(null),
      },
    );
  };

  const openInviteForm = () => {
    // A new invitation replaces the last link, which is never shown again.
    createInvitation.reset();
    setIsInviting(true);
  };

  const pendingPatchFor = (member: EditionMember) =>
    updateMember.isPending && updateMember.variables.userId === member.user_id
      ? updateMember.variables.patch
      : undefined;

  const createdInvitation = createInvitation.data;
  const memberList = members.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <div data-testid="edition-members-screen" className="flex flex-col gap-6">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 space-y-1">
          <Typography.H2>{t(I18nKey.SETTINGS$NAV_MEMBERS)}</Typography.H2>
          <p
            data-testid="settings-page-subtitle"
            className="text-sm leading-5 text-tertiary-light"
          >
            {t(I18nKey.SETTINGS$PAGE_MEMBERS_SUBLINE)}
          </p>
        </div>
        {canManage ? (
          <BrandButton
            type="button"
            variant="primary"
            className="shrink-0 whitespace-nowrap"
            onClick={openInviteForm}
          >
            {t(I18nKey.EDITION$INVITE)}
          </BrandButton>
        ) : null}
      </div>

      {isInviting ? (
        <InviteForm
          roles={assignableRoles}
          isPending={createInvitation.isPending}
          error={
            createInvitation.isError
              ? getEditionErrorMessage(createInvitation.error, t, {
                  conflict: I18nKey.EDITION$ERROR_ALREADY_MEMBER,
                  invalid: I18nKey.EDITION$ERROR_INVALID_EMAIL,
                })
              : null
          }
          onSubmit={(email, role) =>
            createInvitation.mutate(
              { orgId: org.id, email, role },
              { onSuccess: () => setIsInviting(false) },
            )
          }
          onCancel={() => {
            createInvitation.reset();
            setIsInviting(false);
          }}
        />
      ) : null}

      {createdInvitation ? (
        <EditionOneTimeSecret
          label={t(I18nKey.EDITION$INVITE_LINK_FOR, {
            email: createdInvitation.email,
          })}
          value={createdInvitation.invite_url}
          notice={t(I18nKey.EDITION$INVITE_LINK_SHOWN_ONCE)}
          onDone={() => createInvitation.reset()}
        />
      ) : null}

      {actionError ? <EditionPageAlert>{actionError}</EditionPageAlert> : null}

      {members.isPending ? <EditionPageLoading /> : null}
      {members.isError ? (
        <EditionPageAlert>
          {t(I18nKey.EDITION$MEMBERS_LOAD_FAILED)}
        </EditionPageAlert>
      ) : null}
      {members.isSuccess ? (
        <div className="flex flex-col gap-3">
          <div className={settingsListContainerClassName}>
            <table
              aria-label={t(I18nKey.SETTINGS$NAV_MEMBERS)}
              className="w-full table-fixed"
            >
              <thead className={settingsListTableHeadClassName}>
                <tr>
                  <th
                    className={cn(
                      settingsListTableHeaderCellClassName,
                      "w-2/5",
                    )}
                  >
                    {t(I18nKey.SETTINGS$NAME)}
                  </th>
                  <th
                    className={cn(
                      settingsListTableHeaderCellClassName,
                      "w-1/5",
                    )}
                  >
                    {t(I18nKey.EDITION$ROLE)}
                  </th>
                  <th className={settingsListTableHeaderCellClassName}>
                    {t(I18nKey.COMMON$STATUS)}
                  </th>
                  {canManage ? (
                    <th
                      className={cn(
                        settingsListTableHeaderCellClassName,
                        "w-1/4",
                      )}
                    >
                      <span className="sr-only">
                        {t(I18nKey.SETTINGS$ACTIONS)}
                      </span>
                    </th>
                  ) : null}
                </tr>
              </thead>
              <tbody>
                {memberList.map((member) => (
                  <MemberRow
                    key={member.user_id}
                    member={member}
                    isYou={member.user_id === userId}
                    roles={assignableRoles}
                    editable={canManage && !touchesOwnership(member.role)}
                    showActions={canManage}
                    pendingPatch={pendingPatchFor(member)}
                    onUpdate={(patch) => handleUpdate(member, patch)}
                    onRemove={() => setMemberToRemove(member)}
                  />
                ))}
              </tbody>
            </table>
          </div>
          {members.hasNextPage ? (
            <BrandButton
              type="button"
              variant="secondary"
              className="self-center"
              isDisabled={members.isFetchingNextPage}
              onClick={() => members.fetchNextPage()}
            >
              {t(I18nKey.EDITION$LOAD_MORE)}
            </BrandButton>
          ) : null}
        </div>
      ) : null}

      {canManage ? (
        <InvitationsSection
          invitations={invitations}
          canRevoke={(invitation) => !touchesOwnership(invitation.role)}
          onRevoke={setInvitationToRevoke}
        />
      ) : null}

      {memberToRemove ? (
        <ConfirmationModal
          text={t(I18nKey.EDITION$CONFIRM_REMOVE_MEMBER, {
            email: memberToRemove.email,
          })}
          confirmText={t(I18nKey.COMMON$REMOVE)}
          isConfirming={removeMember.isPending}
          onConfirm={handleRemove}
          onCancel={() => setMemberToRemove(null)}
        />
      ) : null}

      {invitationToRevoke ? (
        <ConfirmationModal
          text={t(I18nKey.EDITION$CONFIRM_REVOKE_INVITATION, {
            email: invitationToRevoke.email,
          })}
          confirmText={t(I18nKey.EDITION$REVOKE)}
          isConfirming={revokeInvitation.isPending}
          onConfirm={handleRevoke}
          onCancel={() => setInvitationToRevoke(null)}
        />
      ) : null}
    </div>
  );
}

/**
 * Members of the active org on an edition gateway: everyone with
 * `members.view` sees the list; `members.manage` adds invitations, role and
 * status changes, and removal; ownership needs `members.manage_owners`.
 */
export default function EditionMembersScreen() {
  const { t } = useTranslation("openhands");
  const { data: edition, isPending: isProbing } = useEditionCapabilities();
  const me = useEditionMe();

  if (isProbing) return <EditionPageLoading />;
  if (!edition) return <Navigate to={EDITION_PAGE_FALLBACK_PATH} replace />;
  if (me.isPending) return <EditionPageLoading />;
  if (me.isError) {
    return (
      <EditionPageAlert>
        {t(I18nKey.EDITION$MEMBERS_LOAD_FAILED)}
      </EditionPageAlert>
    );
  }

  const org = me.data.active_org;
  if (!org?.permissions.includes(EDITION_PERMISSIONS.MEMBERS_VIEW)) {
    return <Navigate to={EDITION_PAGE_FALLBACK_PATH} replace />;
  }
  return <MembersPanel org={org} userId={me.data.user.id} />;
}
