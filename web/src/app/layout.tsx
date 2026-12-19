import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import "./globals.css";
import { ApplicationRibbon } from "@/components/ApplicationRibbon";
import { DirectoryTree } from "@/components/DirectoryTree";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
};

export const metadata: Metadata = {
  title: "AR Map — Voice HUD Navigation",
  description:
    "Camera-first AR navigation HUD with circular minimap and voice control",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 1,
  userScalable: false,
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  const handleNodeSelect = (node: any) => {
    console.log('Directory node selected:', node);
    // Could navigate or show path info
  };

  return (
    <html
      lang="en"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col overflow-hidden relative">
        {children}
        <ApplicationRibbon onAppClick={() => {}} />
        <DirectoryTree onNodeSelect={handleNodeSelect} />
      </body>
    </html>
  );
}
