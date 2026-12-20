// @x402/next lazily imports @x402/extensions/bazaar; include it in the trace like Trench Lessons.
const x402Ext = [
  "./node_modules/@x402/extensions/package.json",
  "./node_modules/@x402/extensions/dist/esm/**",
  "./node_modules/@x402/core/**",
  "./node_modules/ajv/**",
  "./node_modules/fast-deep-equal/**",
  "./node_modules/fast-uri/**",
  "./node_modules/json-schema-traverse/**",
  "./node_modules/require-from-string/**",
  "./node_modules/zod/**",
];
export default {
  outputFileTracingIncludes: {
    "/**": ["./data/**"],
    "/api/**": ["./data/**", ...x402Ext],
  },
};
