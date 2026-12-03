/** Best-effort native notifications with a browser fallback. */
export async function systemNotify(title: string, message: string, kind = "info"): Promise<void> {
  try {
    const native = window.pywebview?.api?.notify;
    if (native) {
      const ok = await native(title, message, kind);
      if (ok !== false) return;
    }
  } catch {
    /* fall through */
  }
  try {
    if (!("Notification" in window)) return;
    if (Notification.permission === "granted") new Notification(title, { body: message });
    else if (Notification.permission === "default") {
      const permission = await Notification.requestPermission();
      if (permission === "granted") new Notification(title, { body: message });
    }
  } catch {
    /* optional capability */
  }
}
