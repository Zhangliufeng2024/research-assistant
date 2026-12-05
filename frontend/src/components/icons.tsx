import type { SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement>;

const strokeDefaults = {
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.75,
  strokeLinecap: "round",
  strokeLinejoin: "round",
  "aria-hidden": true,
} as const;

/** 品牌 logo：矿物青绿圆角方块 + 对称几何钢笔尖（与桌面图标 packaging/app_icon.ico 同源）。 */
export function LogoMark(props: IconProps) {
  return (
    <svg viewBox="0 0 64 64" aria-hidden {...props}>
      <defs>
        <linearGradient id="ra-logo-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#14B8A6" />
          <stop offset="1" stopColor="#0F766E" />
        </linearGradient>
        <mask id="ra-nib-cut">
          <rect width="64" height="64" fill="white" />
          <rect x="31.2" y="10.5" width="1.6" height="20" fill="black" />
          <circle cx="32" cy="30.4" r="3.1" fill="black" />
        </mask>
      </defs>
      <rect width="64" height="64" rx="15" fill="url(#ra-logo-g)" />
      <g mask="url(#ra-nib-cut)">
        <path
          d="M32 11 Q41.5 20.5 44.5 30.8 Q43.2 36.5 39 43.2 L25 43.2 Q20.8 36.5 19.5 30.8 Q22.5 20.5 32 11 Z"
          fill="#F7F8FA"
        />
      </g>
      <rect x="23.5" y="46" width="17" height="5.4" rx="2.2" fill="#F7F8FA" />
    </svg>
  );
}

export function IconChat(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5Z" />
    </svg>
  );
}

export function IconTasks(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="m3 17 2 2 4-4" />
      <path d="m3 7 2 2 4-4" />
      <path d="M13 6h8" />
      <path d="M13 12h8" />
      <path d="M13 18h8" />
    </svg>
  );
}

export function IconLibrary(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M2 4h6a4 4 0 0 1 4 4v12a3 3 0 0 0-3-3H2z" />
      <path d="M22 4h-6a4 4 0 0 0-4 4v12a3 3 0 0 1 3-3h7z" />
    </svg>
  );
}

export function IconSettings(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <line x1="21" x2="14" y1="4" y2="4" />
      <line x1="10" x2="3" y1="4" y2="4" />
      <line x1="21" x2="12" y1="12" y2="12" />
      <line x1="8" x2="3" y1="12" y2="12" />
      <line x1="21" x2="16" y1="20" y2="20" />
      <line x1="12" x2="3" y1="20" y2="20" />
      <line x1="14" x2="14" y1="2" y2="6" />
      <line x1="8" x2="8" y1="10" y2="14" />
      <line x1="16" x2="16" y1="18" y2="22" />
    </svg>
  );
}

export function IconSun(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2" />
      <path d="M12 20v2" />
      <path d="m4.93 4.93 1.41 1.41" />
      <path d="m17.66 17.66 1.41 1.41" />
      <path d="M2 12h2" />
      <path d="M20 12h2" />
      <path d="m6.34 17.66-1.41 1.41" />
      <path d="m19.07 4.93-1.41 1.41" />
    </svg>
  );
}

export function IconMoon(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" />
    </svg>
  );
}

/** 总览：项目主页（R15 导航收敛新增，lucide home 同风格）。 */
export function IconHome(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="m3 9 9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
      <path d="M9 22V12h6v10" />
    </svg>
  );
}

/** 研究工作台：锥形瓶（R15 导航收敛新增，lucide flask-conical 同风格）。 */
export function IconFlask(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M10 2v7.5a2 2 0 0 1-.2.9L4.7 20.5a1 1 0 0 0 .9 1.5h12.8a1 1 0 0 0 .9-1.5L14.2 10.4a2 2 0 0 1-.2-.9V2" />
      <path d="M8.5 2h7" />
      <path d="M7 16h10" />
    </svg>
  );
}

/** 通知入口：铃铛（R15 侧栏撤出通知中心后的顶栏入口）。 */
export function IconBell(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
      <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
    </svg>
  );
}

/** 目录/工作区图标（替代 raw emoji 📁） */
export function IconFolder(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z" />
    </svg>
  );
}

/** 执行/落地图标（替代 raw emoji ⚡） */
export function IconBolt(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M13 2 3 14h9l-1 8 10-12h-9l1-8Z" />
    </svg>
  );
}

/** 灵感/记忆图标（替代 raw emoji 💡） */
export function IconSparkle(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9z" />
    </svg>
  );
}

/** 文件文档图标（替代 raw emoji 📎） */
export function IconFileText(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z" />
      <polyline points="14 2 14 8 20 8" />
      <line x1="16" x2="8" y1="13" y2="13" />
      <line x1="16" x2="8" y1="17" y2="17" />
    </svg>
  );
}

/** 归档导出图标 */
export function IconArchive(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <rect width="20" height="5" x="2" y="3" rx="1" />
      <path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8" />
      <path d="M10 12h4" />
    </svg>
  );
}

/** 右向箭头 */
export function IconArrowRight(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <path d="M5 12h14" />
      <path d="m12 5 7 7-7 7" />
    </svg>
  );
}

/** 费用/指标图标 */
export function IconCoins(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <circle cx="8" cy="8" r="6" />
      <path d="M18.09 10.37A6 6 0 1 1 10.34 18" />
      <path d="M7 6h1v4" />
    </svg>
  );
}

/** 算力/Token 图标 */
export function IconCpu(props: IconProps) {
  return (
    <svg {...strokeDefaults} {...props}>
      <rect width="16" height="16" x="4" y="4" rx="2" />
      <rect width="6" height="6" x="9" y="9" rx="1" />
      <path d="M15 2v2" />
      <path d="M15 20v2" />
      <path d="M2 15h2" />
      <path d="M2 9h2" />
      <path d="M20 15h2" />
      <path d="M20 9h2" />
      <path d="M9 2v2" />
      <path d="M9 20v2" />
    </svg>
  );
}
