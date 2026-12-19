const PENDING_JOB_KEY = "dvt_pending_job_id";
const PENDING_RESUME_KEY = "dvt_pending_resume_v1";
const MAX_CARRYOVER_BYTES = 2 * 1024 * 1024; // 2 MB

interface StoredResumePayload {
  name: string;
  type: string;
  dataBase64: string;
}

export function savePendingJobId(jobId: string): void {
  if (typeof window === "undefined" || !jobId.trim()) return;
  try {
    window.sessionStorage.setItem(PENDING_JOB_KEY, jobId.trim());
  } catch {
    // Ignore storage quota / private mode errors
  }
}

export function getPendingJobId(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const val = window.sessionStorage.getItem(PENDING_JOB_KEY);
    return val && val.trim() ? val.trim() : null;
  } catch {
    return null;
  }
}

export function clearPendingJobId(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(PENDING_JOB_KEY);
  } catch {
    // Ignore
  }
}

export async function savePendingResumeFile(file: File): Promise<boolean> {
  if (typeof window === "undefined" || !file || file.size > MAX_CARRYOVER_BYTES) return false;
  try {
    const buffer = await file.arrayBuffer();
    const bytes = new Uint8Array(buffer);
    let binary = "";
    const chunkSize = 0x8000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
    }
    const payload: StoredResumePayload = {
      name: file.name || "resume.pdf",
      type: file.type || "application/octet-stream",
      dataBase64: window.btoa(binary),
    };
    window.sessionStorage.setItem(PENDING_RESUME_KEY, JSON.stringify(payload));
    return true;
  } catch {
    return false;
  }
}

export function consumePendingResumeFile(): File | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(PENDING_RESUME_KEY);
    if (!raw) return null;
    window.sessionStorage.removeItem(PENDING_RESUME_KEY);
    const parsed = JSON.parse(raw) as StoredResumePayload;
    if (!parsed?.dataBase64 || !parsed?.name) return null;
    const binary = window.atob(parsed.dataBase64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    return new File([bytes], parsed.name, { type: parsed.type || "application/octet-stream" });
  } catch {
    return null;
  }
}
