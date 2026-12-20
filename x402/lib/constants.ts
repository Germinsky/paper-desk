export const COINS = ["BTC", "ETH", "SOL", "XRP"] as const;
export type Coin = (typeof COINS)[number];
export const SAMPLE_COIN = "BTC";
export const DISCLAIMER =
  "Paper/simulated data from a paper-trading desk, not financial advice. Not a live trading signal.";
export const PUBLIC_BASE = process.env.PUBLIC_BASE_URL || "http://127.0.0.1:3403";
