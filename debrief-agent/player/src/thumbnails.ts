import { useEffect, useState } from "react";
import type { VideoSourceEntry } from "./types";

const MAX_CACHE_ENTRIES = 200;
const THUMB_WIDTH = 480;
const THUMB_HEIGHT = 270;
const JPEG_QUALITY = 0.85;
const TOTAL_TIMEOUT_MS = 6000;
const SEEK_TIMEOUT_MS = 2000;

interface QueueTask {
  key: string;
  source: VideoSourceEntry;
  subscribers: number;
  canceled: boolean;
  cancelActive?: () => void;
  promise: Promise<string | null>;
  resolve: (value: string | null) => void;
}

const thumbnailCache = new Map<string, string | null>();
const pendingTasks = new Map<string, QueueTask>();
const taskQueue: QueueTask[] = [];
let activeTask: QueueTask | null = null;

function cacheKeyFor(source: VideoSourceEntry): string {
  return `${source.url}|${source.size_bytes}`;
}

function getCached(key: string): { hit: boolean; value: string | null } {
  if (!thumbnailCache.has(key)) {
    return { hit: false, value: null };
  }
  const value = thumbnailCache.get(key) ?? null;
  // Refresh LRU recency order.
  thumbnailCache.delete(key);
  thumbnailCache.set(key, value);
  return { hit: true, value };
}

function setCached(key: string, value: string | null): void {
  if (thumbnailCache.has(key)) {
    thumbnailCache.delete(key);
  }
  thumbnailCache.set(key, value);
  while (thumbnailCache.size > MAX_CACHE_ENTRIES) {
    const oldestKey = thumbnailCache.keys().next().value;
    if (oldestKey === undefined) break;
    thumbnailCache.delete(oldestKey);
  }
}

function computeCaptureTime(source: VideoSourceEntry, duration: number): number {
  if (!Number.isFinite(duration) || duration <= 0) return 0;
  if (source.title_card_seconds != null && source.title_card_seconds >= 0.5) {
    return Math.min(source.title_card_seconds * 0.4, Math.max(0, duration - 0.1));
  }
  if (source.title_card_seconds === 0) {
    if (duration >= 2.0) {
      return Math.min(1.5, duration * 0.15);
    }
    return duration >= 0.4 ? 0.2 : 0;
  }
  if (source.source_group === "field") {
    // Land cleanly inside a 1-second Robonauts title card when present.
    return duration >= 0.6 ? 0.25 : 0;
  }
  if (duration >= 2.0) {
    return Math.min(1.5, duration * 0.15);
  }
  return duration >= 0.4 ? 0.2 : 0;
}

function renderVideoFrame(video: HTMLVideoElement): string | null {
  const vw = video.videoWidth;
  const vh = video.videoHeight;
  if (!vw || !vh) return null;

  const canvas = document.createElement("canvas");
  canvas.width = THUMB_WIDTH;
  canvas.height = THUMB_HEIGHT;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  ctx.fillStyle = "#050505";
  ctx.fillRect(0, 0, THUMB_WIDTH, THUMB_HEIGHT);

  const scale = Math.min(THUMB_WIDTH / vw, THUMB_HEIGHT / vh);
  const drawW = vw * scale;
  const drawH = vh * scale;
  const offsetX = (THUMB_WIDTH - drawW) / 2;
  const offsetY = (THUMB_HEIGHT - drawH) / 2;
  ctx.drawImage(video, offsetX, offsetY, drawW, drawH);

  return canvas.toDataURL("image/jpeg", JPEG_QUALITY);
}

function decodeThumbnail(
  source: VideoSourceEntry,
  task: QueueTask
): Promise<{ aborted: boolean; url: string | null }> {
  return new Promise((resolve) => {
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.preload = "auto";

    let settled = false;
    let seekTimer: number | null = null;
    let totalTimer: number | null = null;

    const cleanup = () => {
      if (seekTimer !== null) {
        window.clearTimeout(seekTimer);
        seekTimer = null;
      }
      if (totalTimer !== null) {
        window.clearTimeout(totalTimer);
        totalTimer = null;
      }
      video.onloadeddata = null;
      video.onseeked = null;
      video.onerror = null;
      task.cancelActive = undefined;
      try {
        video.pause();
        video.removeAttribute("src");
        video.load();
      } catch {
        // Ignore teardown errors from detached media elements.
      }
    };

    const finish = (url: string | null, aborted = false) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve({ aborted, url });
    };

    const captureNow = () => {
      if (settled) return;
      try {
        finish(renderVideoFrame(video), false);
      } catch {
        finish(null, false);
      }
    };

    task.cancelActive = () => finish(null, true);

    if (task.canceled) {
      finish(null, true);
      return;
    }

    totalTimer = window.setTimeout(() => {
      // If a frame already loaded, capture it before giving up completely.
      if (video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0) {
        captureNow();
      } else {
        finish(null, false);
      }
    }, TOTAL_TIMEOUT_MS);

    video.onerror = () => finish(null, false);

    video.onloadeddata = () => {
      if (settled) return;
      if (task.canceled) {
        finish(null, true);
        return;
      }

      const targetTime = computeCaptureTime(source, video.duration);
      if (targetTime <= 0.05) {
        captureNow();
        return;
      }

      video.onseeked = () => {
        if (seekTimer !== null) {
          window.clearTimeout(seekTimer);
          seekTimer = null;
        }
        captureNow();
      };

      seekTimer = window.setTimeout(() => {
        // Fall back to the already-decoded frame if seeking takes too long.
        captureNow();
      }, SEEK_TIMEOUT_MS);

      try {
        video.currentTime = targetTime;
      } catch {
        captureNow();
      }
    };

    video.src = source.url;
  });
}

function drainQueue(): void {
  if (activeTask !== null) return;
  while (taskQueue.length > 0) {
    const next = taskQueue.shift()!;
    if (next.canceled) {
      pendingTasks.delete(next.key);
      next.resolve(null);
      continue;
    }
    activeTask = next;
    void decodeThumbnail(next.source, next)
      .then(({ aborted, url }) => {
        pendingTasks.delete(next.key);
        if (!aborted) {
          setCached(next.key, url);
        }
        next.resolve(url);
      })
      .catch(() => {
        pendingTasks.delete(next.key);
        setCached(next.key, null);
        next.resolve(null);
      })
      .finally(() => {
        activeTask = null;
        drainQueue();
      });
    return;
  }
}

function requestThumbnail(
  source: VideoSourceEntry,
  signal: AbortSignal
): Promise<string | null> {
  const key = cacheKeyFor(source);
  const cached = getCached(key);
  if (cached.hit) {
    return Promise.resolve(cached.value);
  }
  if (signal.aborted) {
    return Promise.resolve(null);
  }

  let task = pendingTasks.get(key);
  if (!task) {
    let resolveFn!: (value: string | null) => void;
    const promise = new Promise<string | null>((resolve) => {
      resolveFn = resolve;
    });
    task = {
      key,
      source,
      subscribers: 0,
      canceled: false,
      promise,
      resolve: resolveFn,
    };
    pendingTasks.set(key, task);
    taskQueue.push(task);
  }

  task.subscribers += 1;
  let released = false;
  const onAbort = () => {
    if (released || !task) return;
    released = true;
    task.subscribers = Math.max(0, task.subscribers - 1);
    if (task.subscribers === 0) {
      task.canceled = true;
      if (task.cancelActive) {
        task.cancelActive();
      } else {
        const idx = taskQueue.indexOf(task);
        if (idx >= 0) {
          taskQueue.splice(idx, 1);
          pendingTasks.delete(task.key);
          task.resolve(null);
        }
      }
    }
  };

  signal.addEventListener("abort", onAbort, { once: true });
  drainQueue();

  return task.promise.finally(() => {
    signal.removeEventListener("abort", onAbort);
    if (!released && task) {
      released = true;
      task.subscribers = Math.max(0, task.subscribers - 1);
    }
  });
}

export function clearThumbnailCache(): void {
  thumbnailCache.clear();
  for (const task of taskQueue.splice(0, taskQueue.length)) {
    task.canceled = true;
    pendingTasks.delete(task.key);
    task.resolve(null);
  }
  if (activeTask) {
    activeTask.canceled = true;
    activeTask.cancelActive?.();
  }
}

export function useVideoThumbnail(source: VideoSourceEntry | null): {
  thumbnailUrl: string | null;
  loading: boolean;
} {
  const sourceKey = source && source.playable ? cacheKeyFor(source) : null;
  const [state, setState] = useState<{
    key: string | null;
    url: string | null;
    loading: boolean;
  }>(() => {
    if (!sourceKey) {
      return { key: null, url: null, loading: false };
    }
    const cached = getCached(sourceKey);
    if (cached.hit) {
      return { key: sourceKey, url: cached.value, loading: false };
    }
    return { key: sourceKey, url: null, loading: true };
  });

  useEffect(() => {
    if (!source || !source.playable || !sourceKey) {
      setState({ key: null, url: null, loading: false });
      return;
    }

    const cached = getCached(sourceKey);
    if (cached.hit) {
      setState({ key: sourceKey, url: cached.value, loading: false });
      return;
    }

    const controller = new AbortController();
    setState({ key: sourceKey, url: null, loading: true });

    void requestThumbnail(source, controller.signal).then((url) => {
      if (!controller.signal.aborted) {
        setState({ key: sourceKey, url, loading: false });
      }
    });

    return () => {
      controller.abort();
    };
  }, [source, sourceKey]);

  if (!sourceKey) {
    return { thumbnailUrl: null, loading: false };
  }
  if (state.key !== sourceKey) {
    const cached = getCached(sourceKey);
    return { thumbnailUrl: cached.hit ? cached.value : null, loading: !cached.hit };
  }
  return { thumbnailUrl: state.url, loading: state.loading };
}
