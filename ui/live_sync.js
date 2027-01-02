/**
 * Focus-aware, non-sticky, coalesced live synchronization controller for Canvas UIs.
 *
 * Guarantees:
 * - Unfocused editable controls (or when !doc.hasFocus()) NEVER permanently block sync.
 * - Rapid bursts of host.state.changed events coalesce into a single sync execution,
 *   bounded by maxWaitMs so continuous streams never starve synchronization.
 * - Events arriving while a sync is in flight trigger at most one trailing sync.
 * - Foreground dirty edits are preserved via { preserveDirty: true }.
 */

export function isEditableElement(el) {
  if (!el || typeof el !== 'object') return false;
  const tag = String(el.tagName || '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
    return !el.disabled && !el.readOnly;
  }
  return Boolean(el.isContentEditable);
}

export function createLiveSyncController({
  doc = globalThis.document,
  win = globalThis.window,
  syncFn,
  isDirtyFn = () => false,
  debounceMs = 60,
  maxWaitMs = 300,
} = {}) {
  let timer = null;
  let maxTimer = null;
  let inFlight = false;
  let pendingWhileInFlight = false;
  let disposed = false;
  let coalescedCount = 0;

  function hasActiveFocusedEditor() {
    if (!doc) return false;
    const focused = typeof doc.hasFocus === 'function' ? Boolean(doc.hasFocus()) : true;
    if (!focused) return false;
    return isEditableElement(doc.activeElement);
  }

  function clearTimers() {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (maxTimer !== null) {
      clearTimeout(maxTimer);
      maxTimer = null;
    }
  }

  async function runSync() {
    if (disposed || typeof syncFn !== 'function') return;
    clearTimers();
    if (inFlight) {
      pendingWhileInFlight = true;
      return;
    }
    inFlight = true;
    pendingWhileInFlight = false;
    // Snapshot and reset count BEFORE awaiting so events arriving mid-flight are preserved
    const batchCount = coalescedCount;
    coalescedCount = 0;
    const preserveDirty = Boolean(isDirtyFn()) || hasActiveFocusedEditor();
    try {
      await syncFn({ preserveDirty, coalescedCount: batchCount });
    } catch {
      // Errors handled by syncFn; never let rejected promise wedge liveSync
    } finally {
      inFlight = false;
      if (!disposed && pendingWhileInFlight) {
        pendingWhileInFlight = false;
        schedule(debounceMs);
      }
    }
  }

  function schedule(delay = debounceMs) {
    if (disposed) return;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
    if (delay <= 0) {
      void runSync();
      return;
    }
    timer = setTimeout(() => {
      timer = null;
      void runSync();
    }, delay);
    timer.unref?.();
    if (maxTimer === null && maxWaitMs > delay) {
      maxTimer = setTimeout(() => {
        maxTimer = null;
        void runSync();
      }, maxWaitMs);
      maxTimer.unref?.();
    }
  }

  function notify() {
    if (disposed) return;
    coalescedCount += 1;
    if (inFlight) {
      pendingWhileInFlight = true;
      return;
    }
    schedule(debounceMs);
  }

  function flushIfPending() {
    if (disposed) return;
    if (timer !== null || maxTimer !== null || pendingWhileInFlight) {
      schedule(0);
    }
  }

  const onBlur = () => flushIfPending();
  const onFocus = () => flushIfPending();
  const onVis = () => {
    if (doc?.visibilityState === 'visible') flushIfPending();
  };

  win?.addEventListener?.('blur', onBlur);
  win?.addEventListener?.('focus', onFocus);
  doc?.addEventListener?.('visibilitychange', onVis);

  function dispose() {
    disposed = true;
    clearTimers();
    win?.removeEventListener?.('blur', onBlur);
    win?.removeEventListener?.('focus', onFocus);
    doc?.removeEventListener?.('visibilitychange', onVis);
  }

  return {
    notify,
    flushIfPending,
    hasActiveFocusedEditor,
    dispose,
  };
}
