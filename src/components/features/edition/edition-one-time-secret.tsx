import { useState } from "react";
import { useTranslation } from "react-i18next";
import { I18nKey } from "#/i18n/declaration";
import { BrandButton } from "#/components/features/settings/brand-button";
import { copyToClipboard } from "#/utils/copy-to-clipboard";
import { formControlFieldClassName } from "#/utils/form-control-classes";
import { cn } from "#/utils/utils";

interface EditionOneTimeSecretProps {
  /** Names the secret; also the read-only field's accessible name. */
  label: string;
  value: string;
  /** Tells the person that the secret will not be shown again. */
  notice: string;
  onDone: () => void;
}

/**
 * A secret the gateway returns only once (an invite link, a new API key),
 * shown read-only with a copy button until the person dismisses it. Callers
 * keep the value only while this is on screen.
 */
export function EditionOneTimeSecret({
  label,
  value,
  notice,
  onDone,
}: EditionOneTimeSecretProps) {
  const { t } = useTranslation("openhands");
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">(
    "idle",
  );

  const handleCopy = async () => {
    setCopyState((await copyToClipboard(value)) ? "copied" : "failed");
  };

  return (
    <section
      aria-label={label}
      className="flex flex-col gap-3 rounded-lg border border-border bg-base-secondary p-4"
    >
      <p className="text-sm font-medium text-contrast">{label}</p>
      <div className="flex gap-2">
        <input
          readOnly
          value={value}
          aria-label={label}
          onFocus={(event) => event.currentTarget.select()}
          className={cn(formControlFieldClassName, "font-mono")}
        />
        <BrandButton
          type="button"
          variant="secondary"
          className="shrink-0"
          onClick={handleCopy}
        >
          {t(
            copyState === "copied"
              ? I18nKey.BUTTON$COPIED
              : I18nKey.BUTTON$COPY,
          )}
        </BrandButton>
      </div>
      <p className="text-xs text-muted">{notice}</p>
      {copyState === "failed" ? (
        <p role="alert" className="text-xs text-feedback-error">
          {t(I18nKey.EDITION$COPY_FAILED)}
        </p>
      ) : null}
      <BrandButton
        type="button"
        variant="primary"
        className="self-start"
        onClick={onDone}
      >
        {t(I18nKey.EDITION$DONE)}
      </BrandButton>
    </section>
  );
}
