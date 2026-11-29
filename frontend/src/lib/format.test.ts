import { describe, expect, it } from "vitest";
import {
  displayUsd,
  formatDurationMinutes,
  displayValue,
  ENTRY_PAIR_WARNING,
  GATO_MINT,
  hasGatoEntryWarning,
  identityStatusLabel,
  UNKNOWN,
} from "./format";

describe("display helpers", () => {
  it("renders UNKNOWN for missing market values", () => {
    expect(displayValue(null)).toBe(UNKNOWN);
    expect(displayValue(undefined)).toBe(UNKNOWN);
    expect(displayValue("")).toBe(UNKNOWN);
    expect(displayUsd(null)).toBe(UNKNOWN);
    expect(displayUsd("not-a-number")).toBe(UNKNOWN);
  });

  it("renders elapsed minutes as a duration", () => {
    expect(formatDurationMinutes(999)).toBe("16h 39m");
    expect(formatDurationMinutes(null)).toBe(UNKNOWN);
  });

  it("keeps extra decimals for tiny token prices", () => {
    expect(displayUsd(0.00001234)).toContain("0.00001234");
  });

  it("does not treat IDENTITY_NOT_CONFIGURED as verified", () => {
    expect(identityStatusLabel({ configured: false, status: "IDENTITY_NOT_CONFIGURED" })).toBe(
      "IDENTITY_NOT_CONFIGURED",
    );
    expect(identityStatusLabel({ configured: true, status: "VERIFIED" })).toBe("VERIFIED");
  });

  it("flags GATO entry pair provenance warning", () => {
    expect(
      hasGatoEntryWarning({
        mint_address: GATO_MINT,
        entry_pair_warning: ENTRY_PAIR_WARNING,
      }),
    ).toBe(true);
    expect(
      hasGatoEntryWarning({
        mint_address: "other",
        entry_pair_warning: null,
      }),
    ).toBe(false);
  });
});
