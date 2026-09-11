import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Ångström Atelier",
  description: "Explore molecular dynamics, measured cavities, and exact-conformation design handoffs.",
  other: {
    "codex-preview": "development",
  },
  icons: {
    icon: "/favicon.svg",
    shortcut: "/favicon.svg",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="antialiased">{children}</body>
    </html>
  );
}
