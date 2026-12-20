export const metadata = { title: "Paper Desk x402", description: "Read-only paper-trading desk data over x402. Paper/simulated, not financial advice." };
export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body style={{ fontFamily: "ui-sans-serif, system-ui, sans-serif", margin: 0, background: "#0b0d10", color: "#e8eaed" }}>{children}</body>
    </html>
  );
}
