interface UsbGlyphProps {
  colorClass?: string;
  showSlash?: boolean;
  className?: string;
}

/**
 * Exact domain USB flash-drive vector extracted verbatim from design/cart-screen.pen
 * (matching design/USB-icon.png) with viewBox [0, 0, 30, 24].
 */
export function UsbGlyph({
  colorClass = "text-hig-ok",
  showSlash = false,
  className = "h-6 w-[34px]",
}: UsbGlyphProps) {
  return (
    <svg
      viewBox="0 0 30 24"
      fill="none"
      aria-hidden="true"
      className={`${colorClass} ${className}`}
    >
      <path
        d="M6.5 5l13 0 0 14-13 0c-3.1 0-5-2.6-5-7 0-4.4 1.9-7 5-7z"
        stroke="currentColor"
        strokeWidth={2}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      <path
        d="M6.2 9.2c0.8 0 1.2 0.6 1.2 2.8 0 2.2-0.4 2.8-1.2 2.8-0.8 0-1.2-0.6-1.2-2.8 0-2.2 0.4-2.8 1.2-2.8z"
        stroke="currentColor"
        strokeWidth={1.8}
      />
      <path
        d="M19.5 7.5l9 0 0 9-9 0z"
        stroke="currentColor"
        strokeWidth={2}
        strokeLinejoin="round"
      />
      <path d="M23.2 9.5l2.2 0 0 1.7-2.2 0z" fill="currentColor" />
      <path d="M23.2 12.8l2.2 0 0 1.7-2.2 0z" fill="currentColor" />
      {showSlash && (
        <path
          d="M3 21L27 3"
          stroke="currentColor"
          strokeWidth={2.2}
          strokeLinecap="round"
        />
      )}
    </svg>
  );
}
