import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  Outlet,
  createRootRouteWithContext,
  HeadContent,
  Scripts,
} from "@tanstack/react-router";
import { Toaster } from "sonner";
import { useEffect } from "react";
import { registerServiceWorker } from "@/lib/pwa";
import { AuthProvider } from "@/lib/auth-context";
import { TypographyProvider } from "@/lib/typography-context";

import appCss from "../styles.css?url";

export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  head: () => ({
    meta: [
      { charSet: "utf-8" },
      { name: "viewport", content: "width=device-width, initial-scale=1, viewport-fit=cover" },
      { name: "theme-color", content: "#2C0F20" },
      { name: "apple-mobile-web-app-title", content: "Zumit" },
      { name: "apple-mobile-web-app-capable", content: "yes" },
      { name: "mobile-web-app-capable", content: "yes" },
      { name: "apple-mobile-web-app-status-bar-style", content: "black-translucent" },
      { title: "Zumit · Tu agenda vive en WhatsApp" },
      { name: "description", content: "Agente de citas por WhatsApp. Agenda, reagenda y confirma sin que toques el teléfono." },
    ],
    links: [
      { rel: "stylesheet", href: appCss },
      { rel: "icon", href: "/favicon.ico", sizes: "any" },
      { rel: "icon", type: "image/png", href: "/favicon.png" },
      { rel: "apple-touch-icon", href: "/apple-touch-icon.png" },
      { rel: "manifest", href: "/manifest.webmanifest" },
    ],
  }),
  shellComponent: RootShell,
  component: RootComponent,
});

function RootShell({ children }: { children: React.ReactNode }) {
  return (
    <html lang="es">
      <head>
        <HeadContent />
      </head>
      <body>
        {children}
        <Scripts />
      </body>
    </html>
  );
}

function RootComponent() {
  const { queryClient } = Route.useRouteContext();
  useEffect(registerServiceWorker, []);
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <TypographyProvider>
          <Outlet />
          <Toaster richColors position="top-right" />
        </TypographyProvider>
      </AuthProvider>
    </QueryClientProvider>
  );
}
