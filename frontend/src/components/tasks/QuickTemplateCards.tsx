/* 首屏快捷任务卡片（V2 4-1）：
 * 在空白新会话页（ChatView）与任务页（TasksView）顶部按当前工作区体系展示
 * 3 张快捷卡片；点击只打开对应任务模板表单并预填默认配置/附件引导，
 * 不创建独立路由或平行模式（仍归口对话/任务两个心智）。
 */
import type { WorkspaceProfileId } from "@/lib/types";

export interface QuickTemplateCardDef {
  workflowId: string;
  label: string;
  desc: string;
  /** 预填到任务主题 / 对话转任务目标的默认描述（引导用户补充关键信息）。 */
  defaultTitle: string;
  defaultGoal: string;
}

export const SCI_EN_QUICK_CARDS: readonly QuickTemplateCardDef[] = [
  {
    workflowId: "paper",
    label: "生成科研初稿",
    desc: "多阶段检索、制图与引文门禁，产出 SCI 期刊初稿 Word",
    defaultTitle: "生成科研初稿",
    defaultGoal:
      "使用论文流水线生成科研初稿：请补充研究主题、实验/数据与目标期刊，并上传相关数据或文献附件。",
  },
  {
    workflowId: "pre_submission_check",
    label: "投稿前体检",
    desc: "对已有 .docx 稿件做引文/结构/数值体检，生成问题清单版",
    defaultTitle: "投稿前体检",
    defaultGoal:
      "对已有 Word 稿件做投稿前体检：请上传 .docx 稿件（可选 .bib 与数据文件），查看体检报告并下载问题清单版。",
  },
  {
    workflowId: "rebuttal",
    label: "审稿返修",
    desc: "逐条回应审稿意见，生成 Response Letter 与修订稿",
    defaultTitle: "审稿返修",
    defaultGoal:
      "处理审稿返修：请上传原稿与审稿意见附件（或粘贴审稿意见），逐条回应并生成返修回复。",
  },
] as const;

export const CN_ENG_QUICK_CARDS: readonly QuickTemplateCardDef[] = [
  {
    workflowId: "quick_zh_paper",
    label: "职称论文快写",
    desc: "工程向导结构化填写，规范快搜直出 GB/T 7714 Word",
    defaultTitle: "职称论文快写",
    defaultGoal:
      "使用工程/职称论文一键快写生成中文 Word 论文：请填写工程师向导（工程名称、概况、工艺要点、检测数据与现行规范）。",
  },
  {
    workflowId: "pre_submission_check",
    label: "工程稿件体检",
    desc: "对已有 .docx 工程稿件做引文/结构/数值体检",
    defaultTitle: "工程稿件体检",
    defaultGoal:
      "对已有 Word 工程稿件做投稿前体检：请上传 .docx 稿件（可选 .bib 与数据文件），查看体检报告并下载问题清单版。",
  },
  {
    workflowId: "data_analysis",
    label: "数据分析与制图",
    desc: "统计检验与出版级图表脚本，上传数据即可分析",
    defaultTitle: "数据分析与制图",
    defaultGoal:
      "进行数据分析与制图：请上传数据文件（.csv/.xlsx 等）并说明分析目标、指标与期望图表。",
  },
] as const;

/** 按工作区体系返回 3 张快捷卡片；未设定画像时默认展示国际学术（sci_en）组。 */
export function getQuickTemplateCards(
  profile: WorkspaceProfileId | null | undefined,
): readonly QuickTemplateCardDef[] {
  if (profile === "cn_eng") return CN_ENG_QUICK_CARDS;
  return SCI_EN_QUICK_CARDS;
}

export interface QuickTemplateCardsProps {
  profile: WorkspaceProfileId | null | undefined;
  onPick: (card: QuickTemplateCardDef) => void;
  className?: string;
  testId?: string;
}

export function QuickTemplateCards({
  profile,
  onPick,
  className = "",
  testId = "quick-template-cards",
}: QuickTemplateCardsProps) {
  const cards = getQuickTemplateCards(profile);
  return (
    <div
      data-testid={testId}
      aria-label="快捷任务模板"
      className={`grid gap-2 sm:grid-cols-3 ${className}`}
    >
      {cards.map((card) => (
        <button
          key={card.workflowId}
          type="button"
          data-testid={`quick-card-${card.workflowId}`}
          onClick={() => onPick(card)}
          className="group flex flex-col items-start gap-1 rounded-xl border border-edge bg-surface px-3 py-2.5 text-left shadow-card transition-all duration-150 hover:-translate-y-px hover:border-accent/40 active:translate-y-0"
        >
          <span className="text-[12.5px] font-semibold text-ink group-hover:text-accent">
            {card.label}
          </span>
          <span className="text-[11.5px] leading-snug text-ink-3">{card.desc}</span>
        </button>
      ))}
    </div>
  );
}

export default QuickTemplateCards;
