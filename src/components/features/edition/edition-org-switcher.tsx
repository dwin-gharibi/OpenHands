import { useId } from "react";
import { useTranslation } from "react-i18next";
import { I18nKey } from "#/i18n/declaration";
import { useEditionMe } from "#/hooks/query/use-edition-me";
import { useEditionSwitchOrg } from "#/hooks/mutation/use-edition-switch-org";
import { formControlFieldClassName } from "#/utils/form-control-classes";

/**
 * The signed-in person's active organization, with a picker when they belong
 * to more than one. Picking another org switches the session to it and
 * reloads Canvas. Renders nothing unless an edition gateway serves Canvas.
 */
export function EditionOrgSwitcher() {
  const { t } = useTranslation("openhands");
  const pickerId = useId();
  const { data: me } = useEditionMe();
  const switchOrg = useEditionSwitchOrg();

  const activeOrg = me?.active_org;
  if (!me || !activeOrg) return null;

  // An instance admin can act in an org they do not belong to.
  const orgs = me.orgs.some((org) => org.id === activeOrg.id)
    ? me.orgs
    : [activeOrg, ...me.orgs];
  // Keep showing the chosen org while the session switches and Canvas reloads.
  const isSwitching = switchOrg.isPending || switchOrg.isSuccess;
  const selectedOrgId = isSwitching ? switchOrg.variables : activeOrg.id;

  return (
    <div
      data-testid="edition-org-switcher"
      className="flex flex-col gap-1 px-2"
    >
      {orgs.length > 1 ? (
        <>
          <label htmlFor={pickerId} className="text-xs text-muted">
            {t(I18nKey.EDITION$ORGANIZATION)}
          </label>
          <select
            id={pickerId}
            value={selectedOrgId}
            disabled={isSwitching}
            onChange={(event) => switchOrg.mutate(event.target.value)}
            className={formControlFieldClassName}
          >
            {orgs.map((org) => (
              <option key={org.id} value={org.id}>
                {org.name}
              </option>
            ))}
          </select>
        </>
      ) : (
        <>
          <span className="text-xs text-muted">
            {t(I18nKey.EDITION$ORGANIZATION)}
          </span>
          <span className="truncate text-sm text-contrast">
            {activeOrg.name}
          </span>
        </>
      )}
      {switchOrg.isError ? (
        <p role="alert" className="text-xs text-feedback-error">
          {t(I18nKey.EDITION$SWITCH_ORGANIZATION_FAILED)}
        </p>
      ) : null}
    </div>
  );
}
