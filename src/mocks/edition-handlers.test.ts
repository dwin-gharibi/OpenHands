import { afterEach, describe, expect, it } from "vitest";
import { applyMockEditionOptIn } from "#/mocks/edition-handlers";
import { isServedByEditionGateway } from "#/api/edition/edition-service.api";
import { setMockEditionGatewayFlag } from "#/fixtures/edition";

/** The localStorage switch a developer sets to try the edition in mock mode. */
const OPT_IN_KEY = "openhands-mock-edition";

afterEach(() => {
  window.localStorage.removeItem(OPT_IN_KEY);
  setMockEditionGatewayFlag(false);
});

describe("edition mock opt-in", () => {
  it("plays an edition gateway once the developer opts in", () => {
    // Arrange
    window.localStorage.setItem(OPT_IN_KEY, "true");

    // Act
    applyMockEditionOptIn();

    // Assert
    expect(isServedByEditionGateway()).toBe(true);
  });

  it("leaves mock mode without a gateway by default", () => {
    // Act
    applyMockEditionOptIn();

    // Assert
    expect(isServedByEditionGateway()).toBe(false);
  });
});
