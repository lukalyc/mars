import assert from "node:assert/strict";
import path from "node:path";
import { describe, it } from "node:test";
import { pathToFileURL } from "node:url";

const BUILD_DIR = process.env.WEB_PORTAL_API_BUILD_DIR;
if (!BUILD_DIR) {
  throw new Error("WEB_PORTAL_API_BUILD_DIR is not set; run via `npm run test:api`.");
}

const {
  DS_LOG_AUTO_LOAD_MAX_BYTES,
  buildPortalShareUrl,
  encodeLogDownloadPathUrl,
  encodeLogPathUrl,
  encodeMediaPathUrl,
  findMatchByParam,
  formatBytes,
  formatMatchDisplayLabel,
  getDsWpilogFiles,
  getPlayableMatchVideos,
  getRobotWpilogFiles,
  getWpilogFiles,
  isAbortError,
  isDsWpilogFile,
  isPlayableVideoFile,
  isWpilogPath,
  parsePortalUrlParams,
  resolveSyncedCamera,
  roundOffsetSec,
} = await import(pathToFileURL(path.join(BUILD_DIR, "src/utils/portalHelpers.js")).href);

function makeFile(overrides = {}) {
  return {
    relative_path: "logs/robot.wpilog",
    original_filename: "robot.wpilog",
    category: "robot_log",
    size_bytes: 1024,
    ...overrides,
  };
}

function makeMatch(overrides = {}) {
  return {
    bundle_id: "2026_TXHOU_Q42",
    event_dir: "2026_TXHOU",
    event_code: "TXHOU",
    match_dir: "042_Q42",
    display_name: "Q42",
    match_type: "Q",
    match_number: 42,
    files: [],
    ...overrides,
  };
}

describe("Web Portal helpers", () => {
  describe("formatMatchDisplayLabel", () => {
    it("maps modern finals E14-E16 to F1-F3 and preserves other labels", () => {
      assert.equal(
        formatMatchDisplayLabel(
          makeMatch({
            event_dir: "2026_TXHOU",
            display_name: "E14",
            match_type: "E",
            match_number: 14,
          })
        ),
        "F1"
      );
      assert.equal(
        formatMatchDisplayLabel(
          makeMatch({
            event_dir: "2026_TXHOU",
            display_name: "E16",
            match_type: "E",
            match_number: 16,
          })
        ),
        "F3"
      );
      assert.equal(
        formatMatchDisplayLabel(
          makeMatch({
            event_dir: "2026_TXHOU",
            display_name: "E13",
            match_type: "E",
            match_number: 13,
          })
        ),
        "E13"
      );
      assert.equal(
        formatMatchDisplayLabel(
          makeMatch({
            event_dir: "2022_TXHOU",
            display_name: "E14",
            match_type: "E",
            match_number: 14,
          })
        ),
        "E14"
      );
      assert.equal(
        formatMatchDisplayLabel(
          makeMatch({
            event_dir: "2026_TXHOU",
            display_name: "Q42",
            match_type: "Q",
            match_number: 42,
          })
        ),
        "Q42"
      );
    });
  });

  describe("isPlayableVideoFile and getPlayableMatchVideos", () => {
    it("keeps .mp4/.mov/.webm/.m4v and excludes .avi", () => {
      const mp4 = makeFile({
        category: "field_video",
        relative_path: "video/field.mp4",
        original_filename: "field.mp4",
      });
      const mov = makeFile({
        category: "field_video",
        relative_path: "video/alt.MOV",
        original_filename: "alt.MOV",
      });
      const webm = makeFile({
        category: "limelight_video",
        relative_path: "limelight/front.webm",
        original_filename: "front.webm",
      });
      const m4v = makeFile({
        category: "limelight_video",
        relative_path: "limelight/rear.m4v",
        original_filename: "rear.m4v",
      });
      const avi = makeFile({
        category: "limelight_video",
        relative_path: "limelight/raw.avi",
        original_filename: "raw.avi",
      });

      assert.equal(isPlayableVideoFile(mp4), true);
      assert.equal(isPlayableVideoFile(mov), true);
      assert.equal(isPlayableVideoFile(webm), true);
      assert.equal(isPlayableVideoFile(m4v), true);
      assert.equal(isPlayableVideoFile(avi), false);

      const grouped = getPlayableMatchVideos(
        makeMatch({ files: [mp4, mov, webm, m4v, avi] })
      );
      assert.deepEqual(
        grouped.field.map((f) => f.relative_path),
        ["video/field.mp4", "video/alt.MOV"]
      );
      assert.deepEqual(
        grouped.limelight.map((f) => f.relative_path),
        ["limelight/front.webm", "limelight/rear.m4v"]
      );
      assert.deepEqual(
        grouped.all.map((f) => f.relative_path),
        ["video/field.mp4", "video/alt.MOV", "limelight/front.webm", "limelight/rear.m4v"]
      );
      assert.deepEqual(getPlayableMatchVideos(null), {
        field: [],
        limelight: [],
        all: [],
      });
    });
  });

  describe("resolveSyncedCamera", () => {
    const field1 = makeFile({
      category: "field_video",
      relative_path: "video/field1.mp4",
      original_filename: "field1.mp4",
    });
    const llMp4 = makeFile({
      category: "limelight_video",
      relative_path: "limelight/front.mp4",
      original_filename: "front.mp4",
    });
    const llAvi = makeFile({
      category: "limelight_video",
      relative_path: "limelight/raw.avi",
      original_filename: "raw.avi",
    });

    it("prefers requested playable camera and falls back cleanly", () => {
      const match = makeMatch({ files: [llAvi, llMp4, field1] });
      assert.equal(
        resolveSyncedCamera(match, "limelight/front.mp4")?.relative_path,
        "limelight/front.mp4"
      );
      assert.equal(
        resolveSyncedCamera(match, "limelight/raw.avi")?.relative_path,
        "video/field1.mp4"
      );
      assert.equal(resolveSyncedCamera(match)?.relative_path, "video/field1.mp4");
      assert.equal(
        resolveSyncedCamera(makeMatch({ files: [llAvi, llMp4] }))?.relative_path,
        "limelight/front.mp4"
      );
      assert.equal(resolveSyncedCamera(makeMatch({ files: [llAvi] })), null);
      assert.equal(resolveSyncedCamera(null, "video/field1.mp4"), null);
    });
  });

  describe("parsePortalUrlParams", () => {
    it("parses valid params, boolean split variants, and negative offset", () => {
      assert.deepEqual(
        parsePortalUrlParams(
          "?event=2026_TXHOU&match=Q42&tab=field_video&split=1&cam=limelight%2Ffront.mp4&t=12.5&offset=-0.75"
        ),
        {
          event: "2026_TXHOU",
          match: "Q42",
          tab: "field_video",
          split: true,
          cam: "limelight/front.mp4",
          t: 12.5,
          offset: -0.75,
        }
      );
      assert.equal(parsePortalUrlParams("?split=true").split, true);
      assert.equal(parsePortalUrlParams("?split=1").split, true);
      assert.equal(parsePortalUrlParams("?split=false").split, false);
      assert.equal(parsePortalUrlParams("?split=0").split, false);
    });

    it("ignores invalid tabs, negative or NaN timestamps, invalid offsets, and blanks", () => {
      assert.deepEqual(
        parsePortalUrlParams(
          "?event=%20%20&match=&tab=bogus&split=maybe&cam=&t=-3&offset=notanumber"
        ),
        {}
      );
      assert.deepEqual(parsePortalUrlParams("?t=NaN&offset=Infinity"), {});
    });

    it("normalizes -0 to +0 and rejects hex/binary literals", () => {
      const zeroRes = parsePortalUrlParams("?t=-0&offset=-0");
      assert.equal(Object.is(zeroRes.t, 0), true);
      assert.equal(Object.is(zeroRes.offset, 0), true);

      const nonDecRes = parsePortalUrlParams("?t=0x10&offset=0b10");
      assert.equal(nonDecRes.t, undefined);
      assert.equal(nonDecRes.offset, undefined);
    });
  });

  describe("buildPortalShareUrl", () => {
    it("omits defaults without trailing '?' and round-trips through parsePortalUrlParams", () => {
      assert.equal(
        buildPortalShareUrl("/portal", {
          tab: "telemetry",
          split: false,
          t: 0,
          offset: 0,
        }),
        "/portal"
      );
      assert.equal(
        buildPortalShareUrl("https://mars.example/portal", {
          t: -5,
          offset: -0,
        }),
        "https://mars.example/portal"
      );

      const url = buildPortalShareUrl("https://mars.example/portal", {
        event: "2026_TXHOU",
        match: "2026_TXHOU_Q42",
        tab: "limelight",
        split: true,
        cam: "limelight/front.mp4",
        t: 14.26,
        offset: -1.346,
      });
      const parsedUrl = new URL(url);
      assert.deepEqual(parsePortalUrlParams(parsedUrl.search), {
        event: "2026_TXHOU",
        match: "2026_TXHOU_Q42",
        tab: "limelight",
        split: true,
        cam: "limelight/front.mp4",
        t: 14.3,
        offset: -1.35,
      });
    });

    it("honors non-zero defaultOffset and encodes special characters in params", () => {
      const withExplicitZero = buildPortalShareUrl(
        "/portal",
        {
          event: "2026_TX #1?a&b",
          match: "match & #1?",
          cam: "limelight/cam #1?a&b.mp4",
          offset: 0,
        },
        2.0
      );
      const zeroUrl = new URL(`https://mars.example${withExplicitZero}`);
      assert.equal(zeroUrl.searchParams.get("offset"), "0");
      assert.equal(zeroUrl.searchParams.get("event"), "2026_TX #1?a&b");
      assert.equal(zeroUrl.searchParams.get("match"), "match & #1?");
      assert.equal(zeroUrl.searchParams.get("cam"), "limelight/cam #1?a&b.mp4");
      assert.deepEqual(parsePortalUrlParams(zeroUrl.search), {
        event: "2026_TX #1?a&b",
        match: "match & #1?",
        cam: "limelight/cam #1?a&b.mp4",
        offset: 0,
      });

      const withDefaultOffset = buildPortalShareUrl(
        "/portal",
        {
          event: "2026_TXHOU",
          offset: 2.0,
        },
        2.0
      );
      assert.equal(withDefaultOffset, "/portal?event=2026_TXHOU");
    });
  });

  describe("findMatchByParam", () => {
    it("matches by bundle_id, match_dir, display_name, then formatted label (case-insensitive)", () => {
      const m1 = makeMatch({
        bundle_id: "2026_TXHOU_E14",
        match_dir: "099_E14",
        display_name: "E14",
        match_type: "E",
        match_number: 14,
      });
      const m2 = makeMatch({
        bundle_id: "f1",
        match_dir: "001_Q1",
        display_name: "Q1",
        match_type: "Q",
        match_number: 1,
      });
      const m3 = makeMatch({
        bundle_id: "other_match_dir",
        match_dir: "E14",
        display_name: "Q2",
        match_type: "Q",
        match_number: 2,
      });
      const matches = [m3, m1, m2];

      // bundle_id beats formatted label F1
      assert.equal(findMatchByParam(matches, "F1"), m2);
      // match_dir beats display_name
      assert.equal(findMatchByParam(matches, "e14"), m3);
      // display_name match
      assert.equal(findMatchByParam(matches, "q1"), m2);
      // formatted label match when no bundle_id/match_dir/display_name collides
      assert.equal(findMatchByParam([m1], "f1"), m1);
      // bundle_id exact (case-insensitive)
      assert.equal(findMatchByParam(matches, "2026_txhou_e14"), m1);
      assert.equal(findMatchByParam(matches, "missing"), null);
      assert.equal(findMatchByParam(matches, "   "), null);
    });
  });

  describe("formatting, log detection, offset rounding, and abort detection", () => {
    it("formats byte sizes", () => {
      assert.equal(formatBytes(0), "0 B");
      assert.equal(formatBytes(-5), "0 B");
      assert.equal(formatBytes(Infinity), "0 B");
      assert.equal(formatBytes(NaN), "0 B");
      assert.equal(formatBytes(512), "512 B");
      assert.equal(formatBytes(1536), "1.5 KB");
      assert.equal(formatBytes(150 * 1024), "150 KB");
      assert.equal(formatBytes(2.5 * 1024 * 1024), "2.5 MB");
      assert.equal(formatBytes(3 * 1024 * 1024 * 1024), "3.0 GB");
    });

    it("encodes log and media URL path segments safely", () => {
      assert.equal(
        encodeLogPathUrl("2026_TXHOU/042 Q42/logs/run 100% #1?a.wpilog"),
        "/api/logs/2026_TXHOU/042%20Q42/logs/run%20100%25%20%231%3Fa.wpilog"
      );

      const match = makeMatch({
        event_dir: "2026 TX#1?",
        match_dir: "042 Q42%2",
      });
      assert.equal(
        encodeMediaPathUrl(match, "limelight/front cam #1?50%.mp4"),
        "/api/media/2026%20TX%231%3F/042%20Q42%252/limelight/front%20cam%20%231%3F50%25.mp4"
      );
      assert.equal(encodeMediaPathUrl(null, "limelight/front.mp4"), "");

      assert.equal(
        encodeLogDownloadPathUrl(match, "logs/sub dir/robot #1?50%.wpilog"),
        "/api/logs/2026%20TX%231%3F/042%20Q42%252/logs/sub%20dir/robot%20%231%3F50%25.wpilog"
      );
      assert.equal(encodeLogDownloadPathUrl(null, "logs/robot.wpilog"), "");
    });

    it("detects .wpilog and .wpilogxz files", () => {
      const wpilog = makeFile({ relative_path: "logs/a.wpilog" });
      const wpilogxz = makeFile({ relative_path: "logs/b.WPILOGXZ" });
      const hoot = makeFile({ relative_path: "logs/c.hoot", category: "hoot_log" });

      assert.equal(isWpilogPath("logs/a.wpilog"), true);
      assert.equal(isWpilogPath("logs/b.WPILOGXZ"), true);
      assert.equal(isWpilogPath("logs/c.hoot"), false);
      assert.deepEqual(
        getWpilogFiles(makeMatch({ files: [wpilog, hoot, wpilogxz] })).map(
          (f) => f.relative_path
        ),
        ["logs/a.wpilog", "logs/b.WPILOGXZ"]
      );
      assert.deepEqual(getWpilogFiles(null), []);
    });

    it("classifies DS .wpilog/.wpilogxz files and sorts deterministically largest-first after robot logs", () => {
      assert.equal(DS_LOG_AUTO_LOAD_MAX_BYTES, 40 * 1024 * 1024);

      const dsCategorized = makeFile({
        relative_path: "driverstation/FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilog",
        original_filename: "FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilog",
        category: "ds_log",
        size_bytes: 2048,
      });
      const dsPrefixOnly = makeFile({
        relative_path: "DriverStation/FIRST_DS_backup.WPILOG",
        original_filename: "FIRST_DS_backup.WPILOG",
        category: "robot_log",
        size_bytes: 4096,
      });
      const dsShortUpperXz = makeFile({
        relative_path: "DS/legacy_b.WPILOGXZ",
        original_filename: "legacy_b.WPILOGXZ",
        category: "other",
        size_bytes: 2048,
      });
      const dsCategoryOtherPath = makeFile({
        relative_path: "logs/custom_ds.wpilog",
        original_filename: "custom_ds.wpilog",
        category: "ds_log",
        size_bytes: 1024,
      });
      const dsTieAlpha = makeFile({
        relative_path: "ds/alpha.wpilog",
        original_filename: "alpha.wpilog",
        category: "ds_log",
        size_bytes: 2048,
      });
      const dsNonWpilog = makeFile({
        relative_path: "driverstation/match.dslog",
        original_filename: "match.dslog",
        category: "ds_log",
      });
      const dsEvents = makeFile({
        relative_path: "driverstation/match.dsevents",
        original_filename: "match.dsevents",
        category: "ds_log",
      });
      const robot1 = makeFile({
        relative_path: "robot/FRC_20270320_140215_TXHOU_Q42.wpilog",
        original_filename: "FRC_20270320_140215_TXHOU_Q42.wpilog",
        category: "robot_log",
        size_bytes: 512,
      });
      const robot2 = makeFile({
        relative_path: "logs/driverstation/foo.wpilog",
        original_filename: "foo.wpilog",
        category: "robot_log",
        size_bytes: 9999,
      });
      const hoot = makeFile({
        relative_path: "driverstation/drive.hoot",
        original_filename: "drive.hoot",
        category: "hoot_log",
      });

      assert.equal(isDsWpilogFile(dsCategorized), true);
      assert.equal(isDsWpilogFile(dsPrefixOnly), true);
      assert.equal(isDsWpilogFile(dsShortUpperXz), true);
      assert.equal(isDsWpilogFile(dsCategoryOtherPath), true);
      assert.equal(isDsWpilogFile(dsTieAlpha), true);
      assert.equal(isDsWpilogFile(dsNonWpilog), false);
      assert.equal(isDsWpilogFile(dsEvents), false);
      assert.equal(isDsWpilogFile(robot1), false);
      assert.equal(isDsWpilogFile(robot2), false);
      assert.equal(isDsWpilogFile(hoot), false);

      const match = makeMatch({
        files: [
          dsCategorized,
          dsNonWpilog,
          dsEvents,
          robot1,
          dsPrefixOnly,
          hoot,
          dsShortUpperXz,
          robot2,
          dsTieAlpha,
          dsCategoryOtherPath,
        ],
      });

      assert.deepEqual(
        getRobotWpilogFiles(match).map((f) => f.relative_path),
        ["robot/FRC_20270320_140215_TXHOU_Q42.wpilog", "logs/driverstation/foo.wpilog"]
      );
      assert.deepEqual(
        getDsWpilogFiles(match).map((f) => f.relative_path),
        [
          "DriverStation/FIRST_DS_backup.WPILOG",
          "driverstation/FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilog",
          "ds/alpha.wpilog",
          "DS/legacy_b.WPILOGXZ",
          "logs/custom_ds.wpilog",
        ]
      );
      assert.deepEqual(
        getWpilogFiles(match).map((f) => f.relative_path),
        [
          "robot/FRC_20270320_140215_TXHOU_Q42.wpilog",
          "logs/driverstation/foo.wpilog",
          "DriverStation/FIRST_DS_backup.WPILOG",
          "driverstation/FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilog",
          "ds/alpha.wpilog",
          "DS/legacy_b.WPILOGXZ",
          "logs/custom_ds.wpilog",
        ]
      );
      assert.deepEqual(getRobotWpilogFiles(null), []);
      assert.deepEqual(getDsWpilogFiles(null), []);
    });

    it("rounds offsets to 2 decimal places without -0", () => {
      assert.equal(roundOffsetSec(1.234), 1.23);
      assert.equal(roundOffsetSec(-1.236), -1.24);
      assert.equal(Object.is(roundOffsetSec(-0.001), 0), true);
    });

    it("detects AbortError instances", () => {
      const err = new Error("aborted");
      err.name = "AbortError";
      assert.equal(isAbortError(err), true);
      if (typeof DOMException !== "undefined") {
        assert.equal(isAbortError(new DOMException("aborted", "AbortError")), true);
      }
      assert.equal(isAbortError(new Error("network")), false);
      assert.equal(isAbortError("AbortError"), false);
    });
  });
});
