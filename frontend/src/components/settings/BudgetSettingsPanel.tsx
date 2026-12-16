import { PermissionModePicker } from "@/components/PermissionModePicker";
import type { PermissionMode } from "@/lib/permissionMode";
import { Card, Hint, NumberField } from "./settingsShared";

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
  permissionMode: PermissionMode;
  onPermissionModeChange: (v: PermissionMode) => void;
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

      <Card title="默认执行权限模式">
        <div className="space-y-3">
          <PermissionModePicker
            value={permissionMode}
            onChange={onPermissionModeChange}
            variant="cards"
          />
          <Hint>
            所有模式下均强制拦截敏感凭据（.env / 私钥）与系统毁灭性命令；单次对话或新建任务时也可在输入框或弹窗中随时临时切换。
          </Hint>
        </div>
      </Card>
    </>
  );
}
