import { spawn } from "node:child_process";
import path from "node:path";

const PHONE_TOOL_PATH = path.resolve(process.cwd(), "..", "..", "phone-tool", "phone_tool.py");
const PYTHON_BIN = process.env.PHONE_TOOL_PYTHON || "python3";
const TIMEOUT_MS = 10_000;

export interface PhoneLookupResult {
  valid: boolean;
  country: string;
  carrier: string;
  line_type: string;
  fraud_score: number;
  spam: boolean;
  voip: boolean;
  prepaid: boolean;
  active: boolean;
  reassigned: boolean;
  dnc: boolean;
  city: string;
  region: string;
}

export class PhoneLookupError extends Error {}

export function lookupPhoneNumber(number: string): Promise<PhoneLookupResult> {
  return new Promise((resolve, reject) => {
    const child = spawn(PYTHON_BIN, [PHONE_TOOL_PATH, number, "--quiet"], {
      cwd: path.dirname(PHONE_TOOL_PATH),
    });

    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new PhoneLookupError("Lookup timed out"));
    }, TIMEOUT_MS);

    child.stdout.on("data", (chunk) => {
      stdout += chunk.toString();
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk.toString();
    });

    child.on("error", (err) => {
      clearTimeout(timer);
      reject(new PhoneLookupError(`Failed to start phone_tool.py: ${err.message}`));
    });

    child.on("close", (code) => {
      clearTimeout(timer);
      if (code !== 0) {
        reject(new PhoneLookupError(`phone_tool.py exited with code ${code}: ${stderr || stdout}`));
        return;
      }
      try {
        const lastLine = stdout.trim().split("\n").filter(Boolean).pop() ?? "";
        const parsed = JSON.parse(lastLine) as PhoneLookupResult & { error?: string };
        if (parsed.error) {
          reject(new PhoneLookupError(parsed.error));
          return;
        }
        resolve(parsed);
      } catch (err) {
        reject(
          new PhoneLookupError(
            `Could not parse phone_tool.py output: ${err instanceof Error ? err.message : String(err)}`,
          ),
        );
      }
    });
  });
}
