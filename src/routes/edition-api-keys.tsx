import { useId, useState } from "react";
import { Navigate } from "react-router";
import { useTranslation } from "react-i18next";
import { I18nKey } from "#/i18n/declaration";
import type {
  EditionApiKey,
  EditionApiKeyCreate,
  EditionOrgSummary,
} from "#/api/edition/edition.types";
import { useEditionCapabilities } from "#/hooks/query/use-edition-capabilities";
import { useEditionMe } from "#/hooks/query/use-edition-me";
import { useEditionApiKeys } from "#/hooks/query/use-edition-api-keys";
import { useEditionCreateApiKey } from "#/hooks/mutation/use-edition-create-api-key";
import { useEditionRevokeApiKey } from "#/hooks/mutation/use-edition-revoke-api-key";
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
import {
  formatEventDate,
  formatEventTimestamp,
} from "#/utils/format-event-timestamp";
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

/** The select value for a key that works in every org of its owner. */
const ALL_ORGS_VALUE = "";

function CreateApiKeyForm({
  orgs,
  isPending,
  error,
  onSubmit,
  onCancel,
}: {
  orgs: EditionOrgSummary[];
  isPending: boolean;
  error: string | null;
  onSubmit: (apiKey: EditionApiKeyCreate) => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation("openhands");
  const orgSelectId = useId();
  const [name, setName] = useState("");
  const [orgId, setOrgId] = useState(ALL_ORGS_VALUE);

  return (
    <form
      aria-label={t(I18nKey.EDITION$CREATE_API_KEY)}
      className="flex flex-col gap-4 rounded-lg border border-border p-4"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit({
          name: name.trim(),
          org_id: orgId === ALL_ORGS_VALUE ? null : orgId,
        });
      }}
    >
      <SettingsInput
        testId="edition-api-key-name"
        label={t(I18nKey.SETTINGS$NAME)}
        type="text"
        value={name}
        onChange={setName}
        required
      />
      <div className="flex flex-col gap-2.5">
        <label htmlFor={orgSelectId} className="text-sm">
          {t(I18nKey.EDITION$ORGANIZATION)}
        </label>
        <select
          id={orgSelectId}
          value={orgId}
          onChange={(event) => setOrgId(event.target.value)}
          className={formControlFieldClassName}
        >
          <option value={ALL_ORGS_VALUE}>
            {t(I18nKey.EDITION$ALL_ORGANIZATIONS)}
          </option>
          {orgs.map((org) => (
            <option key={org.id} value={org.id}>
              {org.name}
            </option>
          ))}
        </select>
      </div>
      {error ? <EditionPageAlert>{error}</EditionPageAlert> : null}
      <div className="flex gap-2">
        <BrandButton
          type="submit"
          variant="primary"
          isDisabled={isPending || !name.trim()}
        >
          {t(I18nKey.EDITION$CREATE)}
        </BrandButton>
        <BrandButton type="button" variant="secondary" onClick={onCancel}>
          {t(I18nKey.BUTTON$CANCEL)}
        </BrandButton>
      </div>
    </form>
  );
}

/** The day in a narrow column; the exact time shows on hover. */
function TimestampCell({ timestamp }: { timestamp: string | null }) {
  const { t, i18n } = useTranslation("openhands");
  return (
    <td
      className={cn(settingsListTableCellClassName, "text-muted")}
      title={
        timestamp === null
          ? undefined
          : (formatEventTimestamp(timestamp, i18n.language) ?? undefined)
      }
    >
      {timestamp === null
        ? t(I18nKey.EDITION$NEVER)
        : (formatEventDate(timestamp, i18n.language) ?? timestamp)}
    </td>
  );
}

function ApiKeysPanel() {
  const { t } = useTranslation("openhands");
  const { data: me } = useEditionMe();
  const apiKeys = useEditionApiKeys();
  const createApiKey = useEditionCreateApiKey();
  const revokeApiKey = useEditionRevokeApiKey();

  const [isCreating, setIsCreating] = useState(false);
  const [keyToRevoke, setKeyToRevoke] = useState<EditionApiKey | null>(null);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  const orgs = me?.orgs ?? [];
  const scopeName = (orgId: string | null) =>
    orgId === null
      ? t(I18nKey.EDITION$ALL_ORGANIZATIONS)
      : (orgs.find((org) => org.id === orgId)?.name ?? orgId);

  const openCreateForm = () => {
    // A new key replaces the last one on screen, which is never shown again.
    createApiKey.reset();
    setIsCreating(true);
  };

  const handleRevoke = () => {
    if (!keyToRevoke) return;
    setRevokeError(null);
    revokeApiKey.mutate(keyToRevoke.id, {
      onError: (error) => setRevokeError(getEditionErrorMessage(error, t)),
      onSettled: () => setKeyToRevoke(null),
    });
  };

  const createdKey = createApiKey.data;

  let list: React.ReactNode;
  if (apiKeys.isPending) list = <EditionPageLoading />;
  else if (apiKeys.isError)
    list = (
      <EditionPageAlert>
        {t(I18nKey.EDITION$API_KEYS_LOAD_FAILED)}
      </EditionPageAlert>
    );
  else if (apiKeys.data.length === 0)
    list = (
      <p className="text-sm text-muted">{t(I18nKey.EDITION$NO_API_KEYS)}</p>
    );
  else
    list = (
      <div className={settingsListContainerClassName}>
        <table
          aria-label={t(I18nKey.SETTINGS$NAV_API_KEYS)}
          className="w-full table-fixed"
        >
          <thead className={settingsListTableHeadClassName}>
            <tr>
              <th className={cn(settingsListTableHeaderCellClassName, "w-1/5")}>
                {t(I18nKey.SETTINGS$NAME)}
              </th>
              <th className={cn(settingsListTableHeaderCellClassName, "w-1/5")}>
                {t(I18nKey.EDITION$ORGANIZATION)}
              </th>
              <th className={settingsListTableHeaderCellClassName}>
                {t(I18nKey.EDITION$CREATED)}
              </th>
              <th className={settingsListTableHeaderCellClassName}>
                {t(I18nKey.EDITION$LAST_USED)}
              </th>
              <th className={settingsListTableHeaderCellClassName}>
                {t(I18nKey.EDITION$EXPIRES)}
              </th>
              <th className={cn(settingsListTableHeaderCellClassName, "w-24")}>
                <span className="sr-only">{t(I18nKey.SETTINGS$ACTIONS)}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {apiKeys.data.map((apiKey) => (
              <tr key={apiKey.id} className={settingsListTableRowClassName}>
                <td
                  className={cn(
                    settingsListTableCellClassName,
                    "truncate text-contrast",
                  )}
                >
                  {apiKey.name}
                </td>
                <td className={cn(settingsListTableCellClassName, "truncate")}>
                  {scopeName(apiKey.org_id)}
                </td>
                <TimestampCell timestamp={apiKey.created_at} />
                <TimestampCell timestamp={apiKey.last_used_at} />
                <TimestampCell timestamp={apiKey.expires_at} />
                <td
                  className={cn(settingsListTableCellClassName, "text-right")}
                >
                  <button
                    type="button"
                    aria-label={t(I18nKey.EDITION$REVOKE_API_KEY, {
                      name: apiKey.name,
                    })}
                    onClick={() => setKeyToRevoke(apiKey)}
                    className={cn(
                      settingsListIconActionButtonClassName,
                      "px-2",
                    )}
                  >
                    {t(I18nKey.EDITION$REVOKE)}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );

  return (
    <div data-testid="edition-api-keys-screen" className="flex flex-col gap-6">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 space-y-1">
          <Typography.H2>{t(I18nKey.SETTINGS$NAV_API_KEYS)}</Typography.H2>
          <p
            data-testid="settings-page-subtitle"
            className="text-sm leading-5 text-tertiary-light"
          >
            {t(I18nKey.SETTINGS$PAGE_API_KEYS_SUBLINE)}
          </p>
        </div>
        <BrandButton
          type="button"
          variant="primary"
          className="shrink-0 whitespace-nowrap"
          onClick={openCreateForm}
        >
          {t(I18nKey.EDITION$CREATE_API_KEY)}
        </BrandButton>
      </div>

      {isCreating ? (
        <CreateApiKeyForm
          orgs={orgs}
          isPending={createApiKey.isPending}
          error={
            createApiKey.isError
              ? getEditionErrorMessage(createApiKey.error, t)
              : null
          }
          onSubmit={(apiKey) =>
            createApiKey.mutate(apiKey, {
              onSuccess: () => setIsCreating(false),
            })
          }
          onCancel={() => {
            createApiKey.reset();
            setIsCreating(false);
          }}
        />
      ) : null}

      {createdKey ? (
        <EditionOneTimeSecret
          label={t(I18nKey.EDITION$NEW_API_KEY, { name: createdKey.name })}
          value={createdKey.key}
          notice={t(I18nKey.EDITION$API_KEY_SHOWN_ONCE)}
          onDone={() => createApiKey.reset()}
        />
      ) : null}

      {revokeError ? <EditionPageAlert>{revokeError}</EditionPageAlert> : null}
      {list}

      {keyToRevoke ? (
        <ConfirmationModal
          text={t(I18nKey.EDITION$CONFIRM_REVOKE_API_KEY, {
            name: keyToRevoke.name,
          })}
          confirmText={t(I18nKey.EDITION$REVOKE)}
          isConfirming={revokeApiKey.isPending}
          onConfirm={handleRevoke}
          onCancel={() => setKeyToRevoke(null)}
        />
      ) : null}
    </div>
  );
}

/** The signed-in person's API keys on an edition gateway; open to everyone. */
export default function EditionApiKeysScreen() {
  const { data: edition, isPending: isProbing } = useEditionCapabilities();

  if (isProbing) return <EditionPageLoading />;
  if (!edition) return <Navigate to={EDITION_PAGE_FALLBACK_PATH} replace />;
  return <ApiKeysPanel />;
}
