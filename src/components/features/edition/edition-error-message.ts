import { isEditionApiError } from "#/api/edition/edition-service.api";
import { I18nKey } from "#/i18n/declaration";

interface EditionErrorMessages {
  /** What a 409 means for this action, e.g. the last-owner rule. */
  conflict?: I18nKey;
  /** What a 422 means for this action, e.g. an invalid email. */
  invalid?: I18nKey;
}

/**
 * The message for a failed edition call. A refused permission and the
 * statuses whose meaning the caller knows get translated copy; anything else
 * shows the gateway's own detail, or a generic error without one.
 */
export function getEditionErrorMessage(
  error: unknown,
  t: (key: I18nKey) => string,
  messages: EditionErrorMessages = {},
): string {
  if (isEditionApiError(error)) {
    if (error.status === 403) return t(I18nKey.EDITION$ERROR_NO_PERMISSION);
    if (error.status === 409 && messages.conflict) return t(messages.conflict);
    if (error.status === 422 && messages.invalid) return t(messages.invalid);
    if (error.detail) return error.detail;
  }
  return t(I18nKey.ERROR$GENERIC);
}
