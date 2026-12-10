"use client";

import { useMemo } from "react";
import QRCode from "qrcode";

/**
 * The `upi://pay` URI as a scannable square.
 *
 * Rendered as SVG rects built from the module matrix, not from the
 * library's own SVG string, for two reasons. It keeps
 * `dangerouslySetInnerHTML` out of a page about money, and it lets the
 * code use the site's own ink and paper so it reads in both themes --
 * a hard-coded black-on-white tile in dark mode is a white flash in the
 * middle of the page.
 *
 * Error correction level M: enough redundancy to survive a phone camera
 * at an angle, without the module count that makes a small tile
 * unscannable.
 */
export function QrCode({ value, size = 232 }: { value: string; size?: number }) {
  const matrix = useMemo(() => {
    try {
      const qr = QRCode.create(value, { errorCorrectionLevel: "M" });
      return { n: qr.modules.size, data: qr.modules.data as Uint8Array };
    } catch {
      return null;
    }
  }, [value]);

  if (!matrix) {
    return (
      <div
        style={{ width: size, height: size }}
        className="flex items-center justify-center rounded-lg border border-line bg-sunk p-4 text-center text-[12px] text-ink-3"
      >
        This code could not be drawn. Use the UPI address below instead.
      </div>
    );
  }

  const { n, data } = matrix;
  /* A quiet zone is part of the spec, not decoration: scanners need the
     clear margin to find the three finder patterns. Four modules. */
  const quiet = 4;
  const span = n + quiet * 2;

  const rects: string[] = [];
  for (let y = 0; y < n; y += 1) {
    let runStart = -1;
    for (let x = 0; x <= n; x += 1) {
      const on = x < n && data[y * n + x] === 1;
      if (on && runStart < 0) runStart = x;
      if (!on && runStart >= 0) {
        // Horizontal runs as one rect each: a 37x37 code is up to 1,369
        // elements drawn one per module, and runs cut that by about
        // two-thirds with no visual difference.
        rects.push(`${runStart + quiet} ${y + quiet} ${x - runStart}`);
        runStart = -1;
      }
    }
  }

  return (
    <svg
      viewBox={`0 0 ${span} ${span}`}
      width={size}
      height={size}
      shapeRendering="crispEdges"
      role="img"
      aria-label="UPI payment QR code"
      className="rounded-lg bg-white p-0"
    >
      {/* White behind the code regardless of theme. A UPI QR has to be
          read by a phone camera held over a screen, and inverting it
          costs scans on cheaper sensors. */}
      <rect width={span} height={span} fill="#ffffff" />
      {rects.map((run) => {
        const [x, y, w] = run.split(" ").map(Number);
        return (
          <rect key={run} x={x} y={y} width={w} height={1} fill="#000000" />
        );
      })}
    </svg>
  );
}
