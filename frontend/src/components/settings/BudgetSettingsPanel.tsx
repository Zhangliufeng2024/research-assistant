import { Card, Field, Hint, inputCls, NumberField } from "./settingsShared";

export interface BudgetSettingsPanelProps {
  maxCost: string;
  onMaxCostChange: (v: string) => void;
  maxTokens: string;
  onMaxTokensChange: (v: string) => void;
  maxTurns: string;
  onMaxTurnsChange: (v: string) => void;
  maxWallSeconds: string;
  onMaxWallSecondsChange: (v: string) => void;
  reqInterval: string;
  onReqIntervalChange: (v: string) => void;
  firstByteTimeout: string;
  onFirstByteTimeoutChange: (v: string) => void;
  approvalMode: string;
  onApprovalModeChange: (v: string) => void;
  permissionMode: string;
  onPermissionModeChange: (v: string) => void;
}

export function BudgetSettingsPanel({
  maxCost,
  onMaxCostChange,
  maxTokens,
  onMaxTokensChange,
  maxTurns,
  onMaxTurnsChange,
  maxWallSeconds,
  onMaxWallSecondsChange,
  reqInterval,
  onReqIntervalChange,
  firstByteTimeout,
  onFirstByteTimeoutChange,
  approvalMode,
  onApprovalModeChange,
  permissionMode,
  onPermissionModeChange,
}: BudgetSettingsPanelProps) {
  return (
    <>
      <Card title="预算与节奏限制">
        <div className="grid gap-4 sm:grid-cols-2">
          <NumberField
            label="成本预算上限（美元）"
            unit="美元，须大于 0"
            value={maxCost}
            onChange={onMaxCostChange}
            min="0"
          />
          <NumberField
            label="Token 总量上限"
            unit="tokens，≥ 1"
            value={maxTokens}
            onChange={onMaxTokensChange}
            min="1"
            step="1"
          />
          <NumberField
            label="轮次上限"
            unit="轮，≥ 1"
            value={maxTurns}
            onChange={onMaxTurnsChange}
            min="1"
            step="1"
          />
          <NumberField
            label="单次任务时长上限（秒）"
            unit="秒，> 0；留空 = 不限制"
            value={maxWallSeconds}
            onChange={onMaxWallSecondsChange}
            min="0"
            step="1"
          />
          <NumberField
            label="请求间隔（秒）"
            unit="秒，≥ 0"
            value={reqInterval}
            onChange={onReqIntervalChange}
            min="0"
          />
          <NumberField
            label="首字节超时（秒）"
            unit="秒，≥ 5"
            value={firstByteTimeout}
            onChange={onFirstByteTimeoutChange}
            min="5"
          />
        </div>
        <div className="mt-4">
          <Hint>
            单次任务的硬性预算（超出即优雅停止并保留已产出内容）与两次模型调用之间的最小间隔。
          </Hint>
        </div>
      </Card>

      <Card title="审批与权限策略">
        <div className="space-y-4">
          <Field label="审批模式">
            <select value={approvalMode} onChange={(e) => onApprovalModeChange(e.target.value)} className={inputCls}>
              <option value="off">自动执行 —— 工具调用直接执行，无需人工确认</option>
              <option value="interactive">交互审批 —— 工具调用前逐次人工确认</option>
            </select>
          </Field>
          <Field label="权限拦截策略">
            <select value={permissionMode} onChange={(e) => onPermissionModeChange(e.target.value)} className={inputCls}>
              <option value="deny_dangerous">拦截高危命令（默认）</option>
              <option value="off">关闭权限拦截</option>
            </select>
          </Field>
        </div>
      </Card>
    </>
  );
}
