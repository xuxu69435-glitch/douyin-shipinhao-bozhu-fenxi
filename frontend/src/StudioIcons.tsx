const paths = {
  mark: <><path d="M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5"/><path d="m10 8 6 4-6 4Z"/></>,
  douyin: <><path d="M13.5 16V4a6 6 0 0 0 5.5 5.5"/><path d="M13.5 15.5a3.5 3.5 0 1 1-3.5-3.5"/></>,
  wxchannels: <path d="M12 12c-2.2-2.7-3.6-4-5.7-4a4 4 0 1 0 0 8c2.1 0 3.5-1.3 5.7-4Zm0 0c2.2 2.7 3.6 4 5.7 4a4 4 0 1 0 0-8c-2.1 0-3.5 1.3-5.7 4Z"/>,
  local: <><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3Z"/></>,
  settings: <><path d="M4 7h16M4 12h16M4 17h16"/><circle cx="8" cy="7" r="2" fill="var(--icon-fill, var(--rail))"/><circle cx="16" cy="12" r="2" fill="var(--icon-fill, var(--rail))"/><circle cx="10" cy="17" r="2" fill="var(--icon-fill, var(--rail))"/></>,
  tasks: <><path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/></>,
  works: <><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16m10-16v16M3 9h4m-4 6h4m10-6h4m-4 6h4"/></>,
  report: <><path d="M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6"/></>,
  link: <><path d="m10 13 4-4m-6 6-1 1a3 3 0 0 1-4-4l4-4a3 3 0 0 1 4 0m2 1 1-1a3 3 0 0 1 4 4l-4 4a3 3 0 0 1-4 0" transform="translate(1 1)"/></>,
  upload: <><path d="M12 15V4m-4 4 4-4 4 4M4 15v5h16v-5"/></>,
  arrow: <path d="M4 12h15m-5-5 5 5-5 5"/>,
  external: <path d="M7 17 17 7M7 7h10v10"/>,
  chevron: <path d="m9 5 7 7-7 7"/>,
  down: <path d="m6 9 6 6 6-6"/>,
  search: <><circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 5 5"/></>,
  monitor: <><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M9 21h6m-3-4v4"/></>,
  time: <><circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/></>,
  check: <path d="m5 12 4 4L19 6"/>,
} as const;

export function StudioIcon({ name }: { name: keyof typeof paths }) {
  return <svg className="studio-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>;
}
