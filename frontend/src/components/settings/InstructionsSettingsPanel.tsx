import { Card, inputCls } from "./settingsShared";

export function InstructionsSettingsPanel({
  instructions,
  onInstructionsChange,
  instrStatus,
}: {
  instructions: string;
  onInstructionsChange: (v: string) => void;
  instrStatus: string;
}) {
  return (
    <Card title="项目长期指令">
      <div className="space-y-3">
        <p className="text-[12px] leading-5 text-ink-3">
          面向整个研究项目的持久要求（领域约定、写作规范、引用风格、数据说明等）。
          会注入到流水线每个子代理的系统提示，随项目数据一起保存。
        </p>
        <textarea
          value={instructions}
          onChange={(e) => onInstructionsChange(e.target.value)}
          rows={10}
          placeholder="例：本文聚焦钙钛矿太阳能电池；引用采用 Nature 格式；图表标题使用中英双语…"
          className={`${inputCls} resize-y font-mono text-[13px]`}
        />
        {instrStatus && <div className="text-[12px] text-ink-2">{instrStatus}</div>}
      </div>
    </Card>
  );
}
