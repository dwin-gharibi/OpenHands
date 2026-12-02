import { useMutation } from "@tanstack/react-query";
import EditionService from "#/api/edition/edition-service.api";

/** Where Canvas restarts after an org switch. */
const EDITION_SWITCH_ORG_RELOAD_PATH = "/";

/**
 * Makes `orgId` the session's active org, then reloads Canvas from the start:
 * the person's workspace, chats and settings all belong to the org, so
 * nothing loaded for the previous org may stay on screen.
 */
export const useEditionSwitchOrg = () =>
  useMutation({
    mutationFn: (orgId: string) => EditionService.setActiveOrg(orgId),
    onSuccess: () => {
      window.location.assign(EDITION_SWITCH_ORG_RELOAD_PATH);
    },
    meta: { disableToast: true },
  });
