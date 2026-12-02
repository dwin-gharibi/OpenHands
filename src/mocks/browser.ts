import { setupWorker } from "msw/browser";
import { handlers } from "./handlers";

export { applyMockEditionOptIn } from "./edition-handlers";

export const worker = setupWorker(...handlers);
