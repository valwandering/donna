#!/usr/bin/env bun
/**
 * Portable bounded subagent delegation runner for donna.
 *
 * Primary execution on Capy uses native orchestration:
 * - Coordinator / synthesis: thread.create / Captain with google/gemini-4-carbon or google/gemini-4-neon
 * - Bounded crew / subagent delegation: subagent.create with deepseek/deepseek-v4.1-flash-ads
 *   (deepseek/deepseek-v4.1-flash-1017 when ads cannot render, e.g. unattended CLI/API triggers)
 *
 * For local / paired-device CLI workflows, this runner validates task envelopes, supports
 * --runner dry-run, and invokes opencode or pi when installed on PATH, returning concise
 * structured JSON deltas so raw transcripts never bloat state Markdown files.
 */

import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

export type RunnerKind = "opencode" | "pi" | "dry-run";
export type RoleKind = "coordinator" | "extractor";

export interface DelegateTaskInput {
  runner: RunnerKind;
  role: RoleKind;
  prompt: string;
  inputPath?: string;
  model?: string;
  timeoutMs?: number;
}

export interface InputSummary {
  path: string;
  kind: "file" | "directory";
  file_count: number;
  total_bytes: number;
  sampled_files: string[];
}

export interface CapyGuidance {
  preferred_api: "thread.create" | "subagent.create";
  recommended_models: string[];
  unattended_model?: string;
  alternative_models?: string[];
  note: string;
}

export interface DelegateEnvelope {
  ok: boolean;
  status: "dry_run" | "completed" | "runner_unavailable" | "validation_error" | "execution_error";
  runner: RunnerKind | string;
  role: RoleKind | string;
  capy_native_guidance: CapyGuidance;
  install_command?: string;
  input_summary: InputSummary | null;
  delta: {
    summary: string;
    raw_output?: string;
    approval_required_note: string;
  };
  error?: string;
}

const VALID_RUNNERS = new Set<string>(["opencode", "pi", "dry-run"]);
const VALID_ROLES = new Set<string>(["coordinator", "extractor"]);

const INSTALL_COMMANDS: Record<"opencode" | "pi", string> = {
  opencode: "bun add -g opencode-ai",
  pi: "bun add -g @mariozechner/pi-coding-agent",
};

export function capyGuidanceForRole(role: RoleKind): CapyGuidance {
  if (role === "coordinator") {
    return {
      preferred_api: "thread.create",
      recommended_models: ["google/gemini-4-carbon", "google/gemini-4-neon"],
      alternative_models: ["deepseek/deepseek-v4.1-flash-ads"],
      note: "On Capy, run coordination and synthesis natively via Captain threads (thread.create) on google/gemini-4-carbon or google/gemini-4-neon; bounded crew delegation threads default to deepseek/deepseek-v4.1-flash-ads.",
    };
  }
  return {
    preferred_api: "subagent.create",
    recommended_models: ["deepseek/deepseek-v4.1-flash-ads"],
    unattended_model: "deepseek/deepseek-v4.1-flash-1017",
    alternative_models: ["google/gemini-4-argon", "particle/particle-1"],
    note: "On Capy, run bounded inbox/document extraction natively via isolated subagents (subagent.create), defaulting to deepseek/deepseek-v4.1-flash-ads; use deepseek/deepseek-v4.1-flash-1017 where ads cannot render (unattended CLI/API/automation triggers).",
  };
}

export function parseArgs(argv: string[]): Partial<DelegateTaskInput> & { taskFile?: string; help?: boolean } {
  const out: Partial<DelegateTaskInput> & { taskFile?: string; help?: boolean } = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "-h" || arg === "--help") {
      out.help = true;
      continue;
    }
    const next = () => {
      if (i + 1 >= argv.length) {
        throw new Error(`Missing value for flag ${arg}`);
      }
      i += 1;
      return argv[i];
    };

    if (arg === "--task") {
      out.taskFile = next();
    } else if (arg === "--runner") {
      out.runner = next() as RunnerKind;
    } else if (arg === "--role") {
      out.role = next() as RoleKind;
    } else if (arg === "--input") {
      out.inputPath = next();
    } else if (arg === "--prompt") {
      out.prompt = next();
    } else if (arg === "--model") {
      out.model = next();
    } else if (arg === "--timeout-ms") {
      out.timeoutMs = Number(next());
    } else {
      throw new Error(`Unknown flag: ${arg}`);
    }
  }
  return out;
}

export function resolveTask(rawFlags: ReturnType<typeof parseArgs>): DelegateTaskInput {
  let fileConfig: Record<string, unknown> = {};
  if (rawFlags.taskFile) {
    const absTask = resolve(rawFlags.taskFile);
    if (!existsSync(absTask)) {
      throw new Error(`Task JSON file does not exist: ${rawFlags.taskFile}`);
    }
    fileConfig = JSON.parse(readFileSync(absTask, "utf-8")) as Record<string, unknown>;
  }

  const runner = (rawFlags.runner ?? (fileConfig.runner as string | undefined) ?? "dry-run") as RunnerKind;
  const role = (rawFlags.role ?? (fileConfig.role as string | undefined) ?? "extractor") as RoleKind;
  const prompt = (rawFlags.prompt ?? (fileConfig.prompt as string | undefined) ?? "").trim();
  const inputPath = rawFlags.inputPath ?? (fileConfig.input as string | undefined) ?? (fileConfig.inputPath as string | undefined);
  const model = rawFlags.model ?? (fileConfig.model as string | undefined);
  const timeoutMs = rawFlags.timeoutMs ?? (typeof fileConfig.timeoutMs === "number" ? fileConfig.timeoutMs : 60_000);

  if (!VALID_RUNNERS.has(runner)) {
    throw new Error(`Invalid --runner '${runner}'. Expected one of: opencode, pi, dry-run.`);
  }
  if (!VALID_ROLES.has(role)) {
    throw new Error(`Invalid --role '${role}'. Expected one of: coordinator, extractor.`);
  }
  if (!prompt) {
    throw new Error("Missing required --prompt <text> (via flag or --task JSON).");
  }
  if (inputPath !== undefined) {
    const absInput = resolve(inputPath);
    if (!existsSync(absInput)) {
      throw new Error(`Input path does not exist: ${inputPath}`);
    }
  }

  return { runner, role, prompt, inputPath, model, timeoutMs };
}

export function summarizeInput(inputPath?: string): { summary: InputSummary | null; boundedContext: string } {
  if (!inputPath) {
    return { summary: null, boundedContext: "" };
  }
  const abs = resolve(inputPath);
  const st = statSync(abs);
  if (st.isFile()) {
    const raw = readFileSync(abs, "utf-8");
    const excerpt = raw.length > 4000 ? `${raw.slice(0, 4000)}\n...[truncated]` : raw;
    return {
      summary: {
        path: inputPath,
        kind: "file",
        file_count: 1,
        total_bytes: st.size,
        sampled_files: [inputPath],
      },
      boundedContext: `File (${inputPath}):\n${excerpt}`,
    };
  }

  const entries = readdirSync(abs, { withFileTypes: true })
    .filter((e) => e.isFile() && !e.name.startsWith("."))
    .sort((a, b) => a.name.localeCompare(b.name));

  let totalBytes = 0;
  const sampled: string[] = [];
  const snippets: string[] = [];

  for (const entry of entries) {
    const full = join(abs, entry.name);
    const fStat = statSync(full);
    totalBytes += fStat.size;
    if (sampled.length < 10) {
      sampled.push(join(inputPath, entry.name));
    }
    if (snippets.length < 5 && (entry.name.endsWith(".md") || entry.name.endsWith(".txt") || entry.name.endsWith(".json"))) {
      const text = readFileSync(full, "utf-8");
      snippets.push(`--- ${entry.name} ---\n${text.slice(0, 800)}`);
    }
  }

  return {
    summary: {
      path: inputPath,
      kind: "directory",
      file_count: entries.length,
      total_bytes: totalBytes,
      sampled_files: sampled,
    },
    boundedContext: snippets.join("\n\n"),
  };
}

function findExecutable(name: string, envPath?: string): string | null {
  const searchPath = envPath ?? process.env.PATH ?? "";
  for (const dir of searchPath.split(":")) {
    if (!dir) continue;
    const candidate = join(dir, name);
    if (existsSync(candidate)) {
      return candidate;
    }
  }
  return null;
}

export async function runDelegation(
  task: DelegateTaskInput,
  options?: { envPath?: string },
): Promise<{ exitCode: number; envelope: DelegateEnvelope; stderrMessage?: string }> {
  const guidance = capyGuidanceForRole(task.role);
  const { summary, boundedContext } = summarizeInput(task.inputPath);
  const approvalNote =
    "Return concise factual deltas only; external messages, payments, deletions, PR merges, and legal filings require explicit user approval (AGENTS.md).";

  if (task.runner === "dry-run") {
    return {
      exitCode: 0,
      envelope: {
        ok: true,
        status: "dry_run",
        runner: "dry-run",
        role: task.role,
        capy_native_guidance: guidance,
        input_summary: summary,
        delta: {
          summary: `Validated ${task.role} task (${summary ? `${summary.file_count} input file(s), ${summary.total_bytes} bytes` : "no input path"}): ${task.prompt}`,
          approval_required_note: approvalNote,
        },
      },
    };
  }

  const binPath = findExecutable(task.runner, options?.envPath);
  const installCmd = INSTALL_COMMANDS[task.runner];

  if (!binPath) {
    const stderrMessage =
      `[donna/delegate] '${task.runner}' is not installed on PATH.\n` +
      `  Primary (Capy Cloud): use Capy native '${guidance.preferred_api}' with ${guidance.recommended_models.join(" or ")}` +
      (guidance.unattended_model ? ` (unattended CLI/API triggers: ${guidance.unattended_model})` : "") +
      ".\n" +
      `  Optional (Local CLI): install '${task.runner}' via: ${installCmd}`;
    return {
      exitCode: 78,
      stderrMessage,
      envelope: {
        ok: false,
        status: "runner_unavailable",
        runner: task.runner,
        role: task.role,
        capy_native_guidance: guidance,
        install_command: installCmd,
        input_summary: summary,
        delta: {
          summary: `External CLI '${task.runner}' not installed; prefer Capy native ${guidance.preferred_api} (${guidance.recommended_models.join(" / ")}) or install locally.`,
          approval_required_note: approvalNote,
        },
        error: `Binary '${task.runner}' not found on PATH.`,
      },
    };
  }

  const composedPrompt = [
    `Role: ${task.role} (donna residential rental operations — concise delta output only, no raw transcript dumps).`,
    `Task: ${task.prompt}`,
    boundedContext ? `Bounded Input Context:\n${boundedContext}` : "",
  ]
    .filter(Boolean)
    .join("\n\n");

  const cmdArgs =
    task.runner === "opencode"
      ? [binPath, "run", ...(task.model ? ["--model", task.model] : []), composedPrompt]
      : [binPath, "-p", ...(task.model ? ["--model", task.model] : []), composedPrompt];

  const proc = Bun.spawn(cmdArgs, {
    stdout: "pipe",
    stderr: "pipe",
  });

  const timeoutMs = task.timeoutMs ?? 60_000;
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    proc.kill();
  }, timeoutMs);

  const [stdoutText, stderrText, code] = await Promise.all([
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
    proc.exited,
  ]);
  clearTimeout(timer);

  if (timedOut || code !== 0) {
    return {
      exitCode: code || 1,
      stderrMessage: stderrText.trim() || undefined,
      envelope: {
        ok: false,
        status: "execution_error",
        runner: task.runner,
        role: task.role,
        capy_native_guidance: guidance,
        input_summary: summary,
        delta: {
          summary: timedOut ? `Runner '${task.runner}' timed out after ${timeoutMs}ms.` : `Runner '${task.runner}' exited with code ${code}.`,
          approval_required_note: approvalNote,
        },
        error: (stderrText || stdoutText || `Exit code ${code}`).trim().slice(0, 1000),
      },
    };
  }

  const trimmedOut = stdoutText.trim();
  return {
    exitCode: 0,
    envelope: {
      ok: true,
      status: "completed",
      runner: task.runner,
      role: task.role,
      capy_native_guidance: guidance,
      input_summary: summary,
      delta: {
        summary: trimmedOut.slice(0, 2000),
        raw_output: trimmedOut.slice(0, 4000),
        approval_required_note: approvalNote,
      },
    },
  };
}

function usage(): string {
  return [
    "Usage: bun run tools/delegate/run.ts [options]",
    "",
    "Options:",
    "  --task <path>                 Load task definition from a JSON file",
    "  --runner <opencode|pi|dry-run> Delegation runner (default: dry-run)",
    "  --role <coordinator|extractor> Task tier (default: extractor)",
    "  --input <path>                Bounded file or directory input",
    "  --prompt <text>               Required instruction for the subagent",
    "  --model <id>                  Optional model identifier for external CLI",
    "  -h, --help                    Show this usage text",
  ].join("\n");
}

export async function cliMain(argv: string[]): Promise<number> {
  try {
    const parsed = parseArgs(argv);
    if (parsed.help) {
      console.log(usage());
      return 0;
    }
    const task = resolveTask(parsed);
    const result = await runDelegation(task);
    if (result.stderrMessage) {
      console.error(result.stderrMessage);
    }
    console.log(JSON.stringify(result.envelope, null, 2));
    return result.exitCode;
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    const errEnvelope: DelegateEnvelope = {
      ok: false,
      status: "validation_error",
      runner: "unknown",
      role: "unknown",
      capy_native_guidance: capyGuidanceForRole("extractor"),
      input_summary: null,
      delta: {
        summary: "Task validation failed.",
        approval_required_note: "Fix task arguments before running delegation.",
      },
      error: message,
    };
    console.error(`[donna/delegate] ERROR: ${message}`);
    console.log(JSON.stringify(errEnvelope, null, 2));
    return 2;
  }
}

if (import.meta.main) {
  const code = await cliMain(process.argv.slice(2));
  process.exit(code);
}
