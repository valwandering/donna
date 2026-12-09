import { chmodSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, test } from "bun:test";
import { parseArgs, resolveTask, runDelegation } from "./run";

describe("tools/delegate/run.ts", () => {
  test("dry-run extractor summarizes bounded input and recommends DeepSeek subagent delegation models", async () => {
    const dir = mkdtempSync(join(tmpdir(), "donna-delegate-test-"));
    try {
      const sampleFile = join(dir, "2026-12-09-solar.md");
      writeFileSync(sampleFile, "# Solar Wi-Fi\nNeed new house Wi-Fi password for inverter reconnection.\n");

      const task = resolveTask(
        parseArgs([
          "--runner",
          "dry-run",
          "--role",
          "extractor",
          "--input",
          dir,
          "--prompt",
          "Extract solar Wi-Fi handoff tasks",
        ]),
      );

      const res = await runDelegation(task);
      expect(res.exitCode).toBe(0);
      expect(res.envelope.ok).toBe(true);
      expect(res.envelope.status).toBe("dry_run");
      expect(res.envelope.capy_native_guidance.preferred_api).toBe("subagent.create");
      expect(res.envelope.capy_native_guidance.recommended_models).toEqual([
        "deepseek/deepseek-v4.1-flash-ads",
      ]);
      expect(res.envelope.capy_native_guidance.unattended_model).toBe("deepseek/deepseek-v4.1-flash-1017");
      expect(res.envelope.capy_native_guidance.alternative_models).toEqual([
        "google/gemini-4-argon",
        "particle/particle-1",
      ]);
      expect(res.envelope.input_summary?.file_count).toBe(1);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test("coordinator role recommends thread.create with carbon/neon models and loads --task JSON", async () => {
    const dir = mkdtempSync(join(tmpdir(), "donna-delegate-json-"));
    try {
      const taskPath = join(dir, "task.json");
      writeFileSync(
        taskPath,
        JSON.stringify({
          runner: "dry-run",
          role: "coordinator",
          prompt: "Synthesize active turnover and small-claims deadlines",
        }),
      );

      const task = resolveTask(parseArgs(["--task", taskPath]));
      const res = await runDelegation(task);
      expect(res.exitCode).toBe(0);
      expect(res.envelope.capy_native_guidance.preferred_api).toBe("thread.create");
      expect(res.envelope.capy_native_guidance.recommended_models).toEqual([
        "google/gemini-4-carbon",
        "google/gemini-4-neon",
      ]);
      expect(res.envelope.capy_native_guidance.alternative_models).toEqual([
        "deepseek/deepseek-v4.1-flash-ads",
      ]);
      expect(res.envelope.capy_native_guidance.note).toContain("deepseek/deepseek-v4.1-flash-ads");
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test("rejects invalid runner, invalid role, missing prompt, or missing input path", () => {
    expect(() => resolveTask(parseArgs(["--runner", "invalid", "--prompt", "hi"]))).toThrow(/Invalid --runner/);
    expect(() => resolveTask(parseArgs(["--role", "invalid", "--prompt", "hi"]))).toThrow(/Invalid --role/);
    expect(() => resolveTask(parseArgs(["--runner", "dry-run"]))).toThrow(/Missing required --prompt/);
    expect(() =>
      resolveTask(parseArgs(["--runner", "dry-run", "--input", "/nonexistent/donna/path", "--prompt", "hi"])),
    ).toThrow(/Input path does not exist/);
  });

  test("missing opencode or pi binary prints Capy native guidance + install command", async () => {
    const emptyBinDir = mkdtempSync(join(tmpdir(), "donna-empty-bin-"));
    try {
      const opencodeTask = resolveTask(
        parseArgs(["--runner", "opencode", "--role", "extractor", "--prompt", "Triage inbox"]),
      );
      const res = await runDelegation(opencodeTask, { envPath: emptyBinDir });
      expect(res.exitCode).toBe(78);
      expect(res.envelope.status).toBe("runner_unavailable");
      expect(res.envelope.install_command).toContain("opencode-ai");
      expect(res.stderrMessage).toContain("subagent.create");

      const piTask = resolveTask(parseArgs(["--runner", "pi", "--role", "extractor", "--prompt", "Triage inbox"]));
      const piRes = await runDelegation(piTask, { envPath: emptyBinDir });
      expect(piRes.exitCode).toBe(78);
      expect(piRes.envelope.install_command).toContain("pi-coding-agent");
    } finally {
      rmSync(emptyBinDir, { recursive: true, force: true });
    }
  });

  test("invokes external runner cleanly when binary is present on PATH", async () => {
    const fakeBinDir = mkdtempSync(join(tmpdir(), "donna-fake-bin-"));
    try {
      const fakePi = join(fakeBinDir, "pi");
      writeFileSync(
        fakePi,
        "#!/usr/bin/env bash\necho '{\"delta\": \"Extracted 1 solar Wi-Fi handoff item\"}'\n",
      );
      chmodSync(fakePi, 0o755);

      const task = resolveTask(
        parseArgs(["--runner", "pi", "--role", "extractor", "--prompt", "Extract action items"]),
      );
      const res = await runDelegation(task, { envPath: fakeBinDir });
      expect(res.exitCode).toBe(0);
      expect(res.envelope.ok).toBe(true);
      expect(res.envelope.status).toBe("completed");
      expect(res.envelope.delta.summary).toContain("Extracted 1 solar Wi-Fi handoff item");
    } finally {
      rmSync(fakeBinDir, { recursive: true, force: true });
    }
  });
});
