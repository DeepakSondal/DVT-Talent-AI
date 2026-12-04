"use client";

import React, { useEffect, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import {
  ChevronLeft,
  ChevronRight,
  FileText,
  Loader2,
  ZoomIn,
  ZoomOut,
  AlertCircle,
} from "lucide-react";
import { Button } from "@/components/ui/Button";
import { candidatesService } from "@/services/candidates.service";

// Served statically from /public/pdf.worker.min.mjs via Cloudflare env.ASSETS (0 bytes in Worker JS)
pdfjs.GlobalWorkerOptions.workerSrc = "/pdf.worker.min.mjs";

interface PdfResumeViewerProps {
  candidateId: string;
  fileName?: string;
}

export function PdfResumeViewer({ candidateId, fileName }: PdfResumeViewerProps) {
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const [contentType, setContentType] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [numPages, setNumPages] = useState<number>(0);
  const [pageNumber, setPageNumber] = useState<number>(1);
  const [scale, setScale] = useState<number>(1.0);

  useEffect(() => {
    let active = true;
    let createdUrl: string | null = null;

    candidatesService
      .fetchResumeBlob(candidateId)
      .then(({ blob, contentType: ct }) => {
        if (!active) return;
        setContentType(ct);
        if (!ct.toLowerCase().includes("pdf") && !(fileName || "").toLowerCase().endsWith(".pdf")) {
          setError("Inline preview supports PDF resumes. Use Download above to view this document.");
          setLoading(false);
          return;
        }
        createdUrl = URL.createObjectURL(blob);
        setObjectUrl(createdUrl);
        setLoading(false);
      })
      .catch(() => {
        if (!active) return;
        setError("No uploaded PDF resume is stored for this candidate yet.");
        setLoading(false);
      });

    return () => {
      active = false;
      if (createdUrl) {
        URL.revokeObjectURL(createdUrl);
      }
    };
  }, [candidateId, fileName]);

  if (loading) {
    return (
      <div
        data-testid="pdf-resume-loading"
        className="flex flex-col items-center justify-center gap-2 rounded-xl border border-border bg-muted/20 py-14 text-xs text-muted-foreground"
      >
        <Loader2 className="h-5 w-5 animate-spin text-primary" />
        <span>Loading inline PDF preview...</span>
      </div>
    );
  }

  if (error || !objectUrl) {
    return (
      <div
        data-testid="pdf-resume-fallback"
        className="flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-border bg-muted/20 p-8 text-center text-xs text-muted-foreground"
      >
        {contentType ? (
          <FileText className="h-6 w-6 text-primary/70" />
        ) : (
          <AlertCircle className="h-6 w-6 text-muted-foreground/70" />
        )}
        <p className="font-semibold text-foreground">Inline PDF Preview Unavailable</p>
        <p className="max-w-xs">{error || "Resume file could not be loaded."}</p>
      </div>
    );
  }

  return (
    <div data-testid="pdf-resume-viewer" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border bg-muted/30 px-3 py-2 text-xs">
        <div className="flex items-center gap-1.5">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setPageNumber((p) => Math.max(1, p - 1))}
            disabled={pageNumber <= 1}
            className="h-7 w-7 p-0"
            aria-label="Previous PDF page"
          >
            <ChevronLeft className="h-4 w-4" />
          </Button>
          <span className="font-medium text-foreground tabular-nums">
            Page {pageNumber} of {numPages || "—"}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setPageNumber((p) => Math.min(numPages || 1, p + 1))}
            disabled={numPages === 0 || pageNumber >= numPages}
            className="h-7 w-7 p-0"
            aria-label="Next PDF page"
          >
            <ChevronRight className="h-4 w-4" />
          </Button>
        </div>

        <div className="flex items-center gap-1">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setScale((s) => Math.max(0.6, Number((s - 0.15).toFixed(2))))}
            className="h-7 w-7 p-0"
            aria-label="Zoom out PDF"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </Button>
          <span className="w-11 text-center text-[11px] font-mono text-muted-foreground">
            {Math.round(scale * 100)}%
          </span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setScale((s) => Math.min(1.8, Number((s + 0.15).toFixed(2))))}
            className="h-7 w-7 p-0"
            aria-label="Zoom in PDF"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>

      <div className="max-h-[460px] overflow-auto rounded-xl border border-border bg-muted/10 p-3 flex justify-center">
        <Document
          file={objectUrl}
          onLoadSuccess={({ numPages: total }) => setNumPages(total)}
          onLoadError={() => setError("Unable to render this PDF file inline. Use Download above.")}
          loading={
            <div className="flex items-center gap-2 py-10 text-xs text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin text-primary" />
              <span>Rendering PDF pages...</span>
            </div>
          }
        >
          <Page
            pageNumber={pageNumber}
            scale={scale}
            width={440}
            renderTextLayer={false}
            renderAnnotationLayer={false}
          />
        </Document>
      </div>
    </div>
  );
}

export default PdfResumeViewer;
