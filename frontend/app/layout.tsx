import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Rail } from "@/components/Rail";
import "./globals.css";

export const metadata: Metadata = { title: "Sonio" };

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <Rail />
        <main>{children}</main>
      </body>
    </html>
  );
}
