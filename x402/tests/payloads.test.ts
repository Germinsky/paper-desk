import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { badCoin, fundingPayload, isCoin, macroPayload, parseCoin, samplePayload, squeezePayload, trackPayload } from "@/lib/data";
import { COINS } from "@/lib/constants";

const data = JSON.parse(readFileSync("data/data.json", "utf8"));

describe("snapshot", () => {
  it("has as_of and a paper/simulated disclaimer", () => {
    expect(data.as_of).toMatch(/2026-/);
    expect(data.disclaimer.toLowerCase()).toMatch(/not financial advice/);
    expect(data.paper).toBe(true);
    expect(data.simulated).toBe(true);
  });
  it("does not invent RSI when the desk did not store it", () => {
    for (const coin of COINS) {
      const c = data.coins[coin];
      if (c.rsi == null) {
        expect(c.rsi_reason).toBeTruthy();
        expect(c.squeeze.missing).toContain("rsi");
      }
    }
  });
});

describe("parseCoin", () => {
  it("accepts whitelist coins case-insensitively", () => {
    expect(parseCoin("btc")).toEqual({ coin: "BTC" });
    expect(isCoin("ETH")).toBe(true);
  });
  it("treats placeholders as missing and DOGE as invalid", () => {
    expect(parseCoin("{coin}")).toMatchObject({ error: "missing" });
    expect(parseCoin("DOGE")).toMatchObject({ error: "invalid", value: "DOGE" });
    expect(badCoin("invalid", "DOGE").error).toBe("invalid_coin");
  });
});

describe("payloads", () => {
  it("squeeze includes verdict, funding, premium, oi, rsi (or null+reason)", () => {
    const p = squeezePayload(data, "BTC");
    expect(p.coin).toBe("BTC");
    expect(["PASS", "BLOCK"]).toContain(p.verdict);
    expect(p.disclaimer).toMatch(/not financial advice/);
    expect(p.as_of).toBeTruthy();
    if (p.rsi == null) expect(p.rsi_reason).toBeTruthy();
  });
  it("funding and macro and track are labeled paper", () => {
    expect(fundingPayload(data, "ETH").paper).toBe(true);
    expect(macroPayload(data).combined_score.score).toBeTypeOf("number");
    const t = trackPayload(data);
    expect(t.label).toMatch(/paper/);
    expect(t.by_account["5x"].win_rate === null || typeof t.by_account["5x"].win_rate === "number").toBe(true);
    expect(samplePayload(data).free).toBe(true);
  });
});
