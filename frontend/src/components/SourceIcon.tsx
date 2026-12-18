import { useId } from "react";
import { Globe } from "lucide-react";

interface Props {
  source: string;
  size?: number;
}

const sourceNames: Record<string, string> = {
  alpha123: "Alpha123",
  slack: "Slack",
  clickup: "ClickUp",
};

export function Alpha123Mark({ size }: { size: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 66 68" aria-hidden="true" focusable="false">
      <path
        d="M13 10.5h40a4 4 0 0 1 4 4V49a6 6 0 0 1-6 6H15a6 6 0 0 1-6-6V14.5a4 4 0 0 1 4-4Z"
        fill="none"
        stroke="#f5b900"
        strokeWidth="4"
        strokeLinejoin="round"
      />
      <path d="M10 22.5h46" fill="none" stroke="#f5b900" strokeWidth="4" />
      <path d="M19 7v8M47 7v8" fill="none" stroke="#f5b900" strokeWidth="4" strokeLinecap="round" />
      <circle cx="46" cy="31" r="3.5" fill="#f5b900" />
    </svg>
  );
}

function SlackMark({ size }: { size: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 122.8 122.8" aria-hidden="true" focusable="false">
      <path fill="#e01e5a" d="M25.8 77.6c0 7.1-5.8 12.9-12.9 12.9S0 84.7 0 77.6s5.8-12.9 12.9-12.9h12.9v12.9zm6.5 0c0-7.1 5.8-12.9 12.9-12.9s12.9 5.8 12.9 12.9v32.3c0 7.1-5.8 12.9-12.9 12.9s-12.9-5.8-12.9-12.9V77.6z" />
      <path fill="#36c5f0" d="M45.2 25.8c-7.1 0-12.9-5.8-12.9-12.9S38.1 0 45.2 0s12.9 5.8 12.9 12.9v12.9H45.2zm0 6.5c7.1 0 12.9 5.8 12.9 12.9s-5.8 12.9-12.9 12.9H12.9C5.8 58.1 0 52.3 0 45.2s5.8-12.9 12.9-12.9h32.3z" />
      <path fill="#2eb67d" d="M97 45.2c0-7.1 5.8-12.9 12.9-12.9s12.9 5.8 12.9 12.9-5.8 12.9-12.9 12.9H97V45.2zm-6.5 0c0 7.1-5.8 12.9-12.9 12.9s-12.9-5.8-12.9-12.9V12.9C64.7 5.8 70.5 0 77.6 0s12.9 5.8 12.9 12.9v32.3z" />
      <path fill="#ecb22e" d="M77.6 97c7.1 0 12.9 5.8 12.9 12.9s-5.8 12.9-12.9 12.9-12.9-5.8-12.9-12.9V97h12.9zm0-6.5c-7.1 0-12.9-5.8-12.9-12.9s5.8-12.9 12.9-12.9h32.3c7.1 0 12.9 5.8 12.9 12.9s-5.8 12.9-12.9 12.9H77.6z" />
    </svg>
  );
}

function ClickUpMark({ size }: { size: number }) {
  const id = useId();
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id={`${id}-top`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#fd71ff" />
          <stop offset="100%" stopColor="#ff7a00" />
        </linearGradient>
        <linearGradient id={`${id}-bottom`} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stopColor="#8a3ffc" />
          <stop offset="100%" stopColor="#0091ff" />
        </linearGradient>
      </defs>
      <g transform="translate(12 13.5) scale(1.2) translate(-12 -13.5)">
        <path d="M4 9.5 12 3.5 20 9.5 16.8 13.4 12 9.3 7.2 13.4Z" fill={`url(#${id}-top)`} />
        <path d="M4.6 15.2Q12 23.4 19.4 15.2L16.4 12.6Q12 18.4 7.6 12.6Z" fill={`url(#${id}-bottom)`} />
      </g>
    </svg>
  );
}

export function SourceIcon({ source, size = 14 }: Props) {
  const name = sourceNames[source] ?? source;
  return (
    <span className="source-icon" title={name} aria-label={`来源：${name}`}>
      {source === "slack" ? (
        <SlackMark size={size} />
      ) : source === "clickup" ? (
        <ClickUpMark size={size} />
      ) : source === "alpha123" ? (
        <Alpha123Mark size={size} />
      ) : (
        <Globe size={size} aria-hidden="true" />
      )}
    </span>
  );
}
