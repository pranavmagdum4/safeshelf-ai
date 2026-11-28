import { useEffect, useState } from "react";
import { getScanImageBlob } from "../api.js";

// Evidence photos are auth-gated (Phase 22 - no more blanket /uploads mount),
// so they can't be a plain <img src="...">; the browser won't send our
// Authorization header for a bare image request. Same blob-fetch pattern
// already used for PDF downloads, just rendered instead of saved.
export default function AuthedImage({ scanId, alt, style }) {
  const [src, setSrc] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let objectUrl = null;
    setSrc(null);
    setFailed(false);

    if (scanId == null) return undefined;

    getScanImageBlob(scanId)
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setSrc(objectUrl);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });

    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [scanId]);

  if (failed) {
    return (
      <div
        style={{
          ...style,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          background: "var(--color-surface-muted)",
          color: "var(--color-text-muted)",
          fontSize: "var(--font-size-xs)",
        }}
      >
        No image
      </div>
    );
  }

  if (!src) {
    return <div style={{ ...style, background: "var(--color-surface-muted)" }} />;
  }

  return <img src={src} alt={alt} style={style} />;
}
