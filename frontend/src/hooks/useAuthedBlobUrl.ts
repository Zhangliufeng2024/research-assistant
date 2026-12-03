import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { apiToken } from "@/lib/apiToken";

export interface AuthedBlobState {
  resolvedUrl: string | null;
  error: string;
  loading: boolean;
}

/**
 * Fetch a protected binary asset with X-RA-Token and expose a lifecycle-managed
 * Blob URL so <img> / <iframe> tags work when local API token auth is enabled.
 */
export function useAuthedBlobUrl(url: string | null): AuthedBlobState {
  const canUseBlob = typeof URL !== "undefined" && typeof URL.createObjectURL === "function";
  const bypassForTestDom = !apiToken() && !canUseBlob;

  const [state, setState] = useState<AuthedBlobState>(() => ({
    resolvedUrl: url && bypassForTestDom ? url : null,
    error: "",
    loading: Boolean(url && !bypassForTestDom),
  }));

  useEffect(() => {
    if (!url) {
      setState({ resolvedUrl: null, error: "", loading: false });
      return;
    }
    if (bypassForTestDom) {
      setState({ resolvedUrl: url, error: "", loading: false });
      return;
    }

    let active = true;
    let createdUrl: string | null = null;
    setState({ resolvedUrl: null, error: "", loading: true });

    api
      .fetchBlobUrl(url)
      .then((objectUrl) => {
        if (!active) {
          URL.revokeObjectURL(objectUrl);
          return;
        }
        createdUrl = objectUrl;
        setState({ resolvedUrl: objectUrl, error: "", loading: false });
      })
      .catch((err: unknown) => {
        if (!active) return;
        const msg = err instanceof Error ? err.message : "加载失败";
        setState({ resolvedUrl: null, error: msg || "加载失败", loading: false });
      });

    return () => {
      active = false;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [url, bypassForTestDom]);

  return state;
}
