import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider } from "react-router";
import { retryDelay, retryRead, setUnauthenticatedHandler } from "./api";
import { dropOldDrafts } from "./pages/Answer";
import { router } from "./routes";
import { applyTheme } from "./theme";
import "@fontsource-variable/newsreader/opsz.css";
import "./styles.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      refetchOnWindowFocus: true,
      retry: retryRead, // a read over the learner's per-minute limit is fetched again after the wait (api.ts)
      retryDelay,
    },
  },
});

applyTheme();
dropOldDrafts();

// Only for the offline page (public/sw.js, 2026-11-29); not in development, where Vite serves the files.
if (import.meta.env.PROD && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {
      /* no offline page then; everything else works */
    });
  });
}

setUnauthenticatedHandler(() => {
  queryClient.clear();
  if (window.location.pathname !== "/login") {
    void router.navigate(`/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}${window.location.hash}`);
  }
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
