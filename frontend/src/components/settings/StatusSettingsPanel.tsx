import { Card, InfoRow, onoff, type StatusInfo } from "./settingsShared";

export function StatusSettingsPanel({ sys }: { sys: StatusInfo | null }) {
  if (!sys) {
    return <div className="py-12 text-center text-sm text-ink-3">正在获取系统运行状态…</div>;
  }

  return (
    <>
      <Card title="模型与端点">
        <InfoRow label="主模型" value={sys.model} mono />
        <InfoRow label="快速模型" value={sys.model_profiles?.fast || ""} mono />
        <InfoRow label="服务协议" value={sys.provider} />
        <InfoRow label="API Host" value={sys.base_url_host} mono />
        <InfoRow label="输出目录" value={sys.output_folder} mono />
      </Card>
      <Card title="机制开关">
        <InfoRow label="重复调用阈值" value={String(sys.repeat_limit ?? "")} mono />
        <InfoRow label="流水线状态机" value={onoff(sys.pipeline)} />
        <InfoRow label="自动续跑" value={onoff(sys.auto_continue)} />
      </Card>
      <Card title="运行环境">
        <InfoRow label="工作区系统" value={sys.workspace_profile_label || "兼容模式（未绑定）"} />
        <InfoRow label="版本" value={sys.version} mono />
        <InfoRow label="Python" value={sys.python} mono />
        <InfoRow label="活动任务" value={String(sys.active_tasks ?? "")} />
      </Card>
    </>
  );
}
