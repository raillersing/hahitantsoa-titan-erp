import { describe, expect, it } from "vitest";
import { whatsappLink, whatsappNumber } from "./whatsapp";

describe("WhatsApp links", () => {
  it.each([
    ["034 00 00 333", "261340000333"],
    ["+261 34 00 00 333", "261340000333"],
    ["00261 34 00 00 333", "261340000333"],
    ["261340000333", "261340000333"],
    ["+33 6 12 34 56 78", "33612345678"],
    ["+261 034 00 00 333", null],
    ["034 00 00 333 / 033 00 00 333", null],
    ["+261340000333 ext 12", null],
    ["034", null],
    ["", null],
  ])("normalizes %s safely", (input, expected) => {
    expect(whatsappNumber(input)).toBe(expected);
  });
  it("preserves the exact message including accents and special characters", () => {
    const text = "Bonjour, solde dû : 10 000 Ar & merci.\nÀ bientôt !";
    const link = whatsappLink("034 00 00 333", text);
    expect(link).not.toBeNull();
    expect(new URL(link!).hostname).toBe("wa.me");
    expect(new URL(link!).pathname).toBe("/261340000333");
    expect(new URL(link!).searchParams.get("text")).toBe(text);
    expect(whatsappLink("034", text)).toBeNull();
  });
});
