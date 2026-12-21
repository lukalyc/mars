import { useCallback, useEffect, useRef, type RefObject } from "react";

const DEFAULT_FRAME_SECONDS = 1 / 30;
const MAX_SAMPLES = 15;

/**
 * Finds the time one frame before or after the frame on screen.
 *
 * Browsers do not expose a video's frame rate, so it is measured from frames shown during playback.
 */
export function useFrameStep(videoRef: RefObject<HTMLVideoElement | null>, sourceUrl: string) {
  const shownFrameRef = useRef<number | null>(null);
  const samplesRef = useRef<number[]>([]);

  useEffect(() => {
    const v = videoRef.current;
    shownFrameRef.current = null;
    samplesRef.current = [];
    if (!v || !("requestVideoFrameCallback" in v)) return;

    let previous: VideoFrameCallbackMetadata | null = null;
    let handle = 0;
    const onFrame: VideoFrameRequestCallback = (_now, frame) => {
      // Above 1x the browser may drop frames, which would make them look longer than they are.
      if (previous && !v.paused && !v.seeking && v.playbackRate <= 1) {
        const frames = frame.presentedFrames - previous.presentedFrames;
        const seconds = (frame.mediaTime - previous.mediaTime) / frames;
        if (seconds > 0.002 && seconds < 1.05) {
          samplesRef.current = [...samplesRef.current, seconds].slice(-MAX_SAMPLES);
        }
      }
      previous = frame;
      shownFrameRef.current = frame.mediaTime;
      handle = v.requestVideoFrameCallback(onFrame);
    };
    handle = v.requestVideoFrameCallback(onFrame);
    return () => v.cancelVideoFrameCallback(handle);
  }, [videoRef, sourceUrl]);

  return useCallback((fromTime: number, direction: 1 | -1): number => {
    const samples = [...samplesRef.current].sort((a, b) => a - b);
    const frameSeconds =
      samples.length >= 3 ? samples[Math.floor(samples.length / 2)] : DEFAULT_FRAME_SECONDS;
    const shown = shownFrameRef.current;
    // Aim for the middle of a frame so rounding can never land on the wrong side of its edge.
    const base =
      shown !== null && fromTime >= shown - 0.001 && fromTime < shown + frameSeconds
        ? shown + frameSeconds / 2
        : fromTime;
    return base + direction * frameSeconds;
  }, []);
}
