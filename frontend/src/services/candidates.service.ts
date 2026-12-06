/**
 * DVT Talent AI — Candidates Service
 */
import http from "@/lib/http";
import type { Candidate, PaginatedResponse } from "@/types";

export interface CandidateListParams {
  page?: number;
  search?: string;
  status?: string;
  min_score?: number;
  job_id?: string;
}

export const candidatesService = {
  list: (params?: CandidateListParams): Promise<PaginatedResponse<Candidate>> =>
    http.get("/candidates", { params }).then((r) => r.data),

  get: (id: string): Promise<Candidate> =>
    http.get(`/candidates/${id}`).then((r) => r.data),

  create: (data: Partial<Candidate>): Promise<Candidate> =>
    http.post("/candidates", data).then((r) => r.data),

  updateStatus: (id: string, status: string): Promise<Candidate> =>
    http.patch(`/candidates/${id}/status`, null, { params: { status } }).then((r) => r.data),

  addNote: (id: string, note: string): Promise<{ notes: string[] }> =>
    http.post(`/candidates/${id}/notes`, { note }).then((r) => r.data),

  scheduleInterview: (
    id: string,
    payload: { scheduled_date: string; scheduled_time?: string; job_id?: string }
  ): Promise<{
    scheduled_interviews: Array<{ scheduled_date: string; scheduled_time: string }>;
    status: string;
    ics_download_url?: string;
  }> =>
    http.post(`/candidates/${id}/interviews`, payload).then((r) => r.data),

  downloadInterviewIcs: async (id: string, jobId?: string): Promise<void> => {
    const response = await http.get(`/candidates/${id}/interviews/ics`, {
      params: jobId ? { job_id: jobId } : undefined,
      responseType: "blob",
    });
    const blob = new Blob([response.data], { type: "text/calendar;charset=utf-8" });
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", `interview_${id}.ics`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.URL.revokeObjectURL(url);
  },

  downloadDossierPdf: async (id: string, jobId?: string): Promise<void> => {
    const response = await http.get(`/candidates/${id}/dossier/pdf`, {
      params: jobId ? { job_id: jobId } : undefined,
      responseType: "blob",
    });
    const blob = new Blob([response.data], { type: "application/pdf" });
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", `candidate_dossier_${id}.pdf`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.URL.revokeObjectURL(url);
  },

  fetchResumeBlob: async (id: string): Promise<{ blob: Blob; contentType: string }> => {
    const response = await http.get(`/candidates/${id}/resume/download`, {
      responseType: "blob",
    });
    const contentType = String(response.headers["content-type"] || "application/octet-stream");
    return {
      blob: new Blob([response.data], { type: contentType }),
      contentType,
    };
  },

  uploadResume: (id: string, file: File): Promise<any> => {
    const formData = new FormData();
    formData.append("file", file);
    return http.post(`/candidates/${id}/resume`, formData, {
      headers: { "Content-Type": "multipart/form-data" },
    }).then((r) => r.data);
  },

  uploadNewResume: (file: File): Promise<any> => {
    const formData = new FormData();
    formData.append("file", file);
    return http.post("/candidates/upload", formData, {
      headers: { "Content-Type": "multipart/form-data" },
    }).then((r) => r.data);
  },

  downloadResume: async (id: string, filename?: string): Promise<void> => {
    const response = await http.get(`/candidates/${id}/resume/download`, {
      responseType: "blob",
    });
    const blob = new Blob([response.data], {
      type: String(response.headers["content-type"] || "application/octet-stream"),
    });
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", filename || `candidate_resume_${id}.pdf`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.URL.revokeObjectURL(url);
  },

  getResumeDetails: (id: string): Promise<any> =>
    http.get(`/candidates/${id}/resume/details`).then((r) => r.data),

  export: (): Promise<any> =>
    http.get("/candidates/export", { responseType: "blob" }),
};

export default candidatesService;
