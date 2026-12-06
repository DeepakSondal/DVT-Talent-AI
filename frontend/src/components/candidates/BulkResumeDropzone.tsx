"use client";

import React, { useCallback, useState } from "react";
import { useDropzone, type FileRejection } from "react-dropzone";
import { Upload, FileText, CheckCircle2, AlertCircle, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";

export interface DropzoneUploadResult {
  fileName: string;
  status: "uploading" | "done" | "error";
  error?: string;
}

interface BulkResumeDropzoneProps {
  onUploadFiles: (
    files: File[],
    onProgress: (fileName: string, status: "uploading" | "done" | "error", error?: string) => void
  ) => Promise<void>;
  disabled?: boolean;
}

const MAX_FILE_BYTES = 10 * 1024 * 1024; // 10 MB

export function BulkResumeDropzone({ onUploadFiles, disabled = false }: BulkResumeDropzoneProps) {
  const [items, setItems] = useState<DropzoneUploadResult[]>([]);
  const [isProcessing, setIsProcessing] = useState(false);

  const handleProgress = useCallback(
    (fileName: string, status: "uploading" | "done" | "error", error?: string) => {
      setItems((prev) =>
        prev.map((it) => (it.fileName === fileName ? { ...it, status, error } : it))
      );
    },
    []
  );

  const onDrop = useCallback(
    async (acceptedFiles: File[], rejectedFiles: FileRejection[]) => {
      const rejectedEntries: DropzoneUploadResult[] = rejectedFiles.map((rej) => ({
        fileName: rej.file.name,
        status: "error",
        error: rej.errors[0]?.message || "Unsupported file type or size (> 10 MB)",
      }));

      const queuedEntries: DropzoneUploadResult[] = acceptedFiles.map((f) => ({
        fileName: f.name,
        status: "uploading",
      }));

      setItems([...queuedEntries, ...rejectedEntries]);
      if (acceptedFiles.length === 0) return;

      setIsProcessing(true);
      try {
        await onUploadFiles(acceptedFiles, handleProgress);
      } finally {
        setIsProcessing(false);
      }
    },
    [onUploadFiles, handleProgress]
  );

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop,
    disabled: disabled || isProcessing,
    maxSize: MAX_FILE_BYTES,
    multiple: true,
    accept: {
      "application/pdf": [".pdf"],
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document": [".docx"],
      "application/msword": [".doc"],
      "text/plain": [".txt"],
    },
  });

  return (
    <div data-testid="bulk-resume-dropzone" className="space-y-3">
      <div
        {...getRootProps()}
        className={cn(
          "p-8 border-2 border-dashed rounded-xl flex flex-col items-center justify-center text-center cursor-pointer transition-colors",
          isDragActive
            ? "border-primary bg-primary/5"
            : "border-border hover:border-primary/50 bg-muted/10",
          (disabled || isProcessing) && "opacity-60 cursor-not-allowed"
        )}
      >
        <input {...getInputProps()} data-testid="bulk-resume-file-input" />
        <Upload className="w-8 h-8 text-primary/80 mb-2" />
        <p className="text-xs font-semibold text-foreground">
          {isDragActive
            ? "Drop resume files to parse..."
            : "Drag & drop multiple resumes here, or click to select"}
        </p>
        <p className="text-[11px] text-muted-foreground mt-1">
          Bulk intake supported — PDF, DOCX, DOC, or TXT up to 10 MB each
        </p>
      </div>

      {items.length > 0 && (
        <div className="max-h-44 overflow-y-auto space-y-1.5 pr-1">
          {items.map((item, idx) => (
            <div
              key={`${item.fileName}-${idx}`}
              data-testid="bulk-upload-item"
              className="flex items-center justify-between gap-2 rounded-lg border border-border bg-muted/30 px-3 py-2 text-xs"
            >
              <div className="flex items-center gap-2 min-w-0">
                <FileText className="w-3.5 h-3.5 text-primary shrink-0" />
                <span className="truncate font-medium text-foreground">{item.fileName}</span>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                {item.status === "uploading" && (
                  <span className="inline-flex items-center gap-1 text-[11px] text-primary font-medium">
                    <Loader2 className="w-3 h-3 animate-spin" /> Parsing...
                  </span>
                )}
                {item.status === "done" && (
                  <span className="inline-flex items-center gap-1 text-[11px] text-emerald-600 dark:text-emerald-400 font-semibold">
                    <CheckCircle2 className="w-3.5 h-3.5" /> Imported
                  </span>
                )}
                {item.status === "error" && (
                  <span
                    title={item.error}
                    className="inline-flex items-center gap-1 text-[11px] text-destructive font-semibold"
                  >
                    <AlertCircle className="w-3.5 h-3.5" /> Failed
                  </span>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
