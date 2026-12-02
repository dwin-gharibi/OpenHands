import { LoadingSpinner } from "#/components/shared/loading-spinner";

/** Where an edition page sends people who cannot use it. */
export const EDITION_PAGE_FALLBACK_PATH = "/settings";

export function EditionPageLoading() {
  return (
    <div className="flex justify-center p-8">
      <LoadingSpinner size="small" />
    </div>
  );
}

/** A failure on an edition page, announced to assistive technology. */
export function EditionPageAlert({ children }: { children: React.ReactNode }) {
  return (
    <p role="alert" className="text-sm text-feedback-error">
      {children}
    </p>
  );
}
