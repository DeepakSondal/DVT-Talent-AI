"use client";

import React, { useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { CandidateCardData } from "./CandidateCard";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { CheckSquare, Square, ArrowUpDown, Eye } from "lucide-react";

interface CandidateTanstackTableProps {
  candidates: CandidateCardData[];
  selectedIds: string[];
  onToggleSelect: (id: string) => void;
  onToggleSelectAll: () => void;
  onPreview: (candidate: CandidateCardData) => void;
}

type SortField = "name" | "score";
const ROW_HEIGHT_PX = 68;

export function CandidateTanstackTable({
  candidates,
  selectedIds,
  onToggleSelect,
  onToggleSelectAll,
  onPreview,
}: CandidateTanstackTableProps) {
  const [sortField, setSortField] = useState<SortField>("score");
  const [sortDesc, setSortDesc] = useState<boolean>(true);
  const parentRef = useRef<HTMLDivElement>(null);

  const isAllSelected = candidates.length > 0 && selectedIds.length === candidates.length;

  const toggleSort = (field: SortField) => {
    if (sortField === field) {
      setSortDesc((prev) => !prev);
    } else {
      setSortField(field);
      setSortDesc(field === "score");
    }
  };

  const sortedCandidates = useMemo(() => {
    const copy = [...candidates];
    copy.sort((a, b) => {
      let cmp = 0;
      if (sortField === "score") {
        cmp = (a.score || 0) - (b.score || 0);
      } else {
        const nameA = `${a.first_name} ${a.last_name}`.toLowerCase();
        const nameB = `${b.first_name} ${b.last_name}`.toLowerCase();
        cmp = nameA.localeCompare(nameB);
      }
      return sortDesc ? -cmp : cmp;
    });
    return copy;
  }, [candidates, sortField, sortDesc]);

  const rowVirtualizer = useVirtualizer({
    count: sortedCandidates.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_HEIGHT_PX,
    overscan: 8,
  });

  const virtualRows = rowVirtualizer.getVirtualItems();

  return (
    <Card
      data-testid="virtualized-candidate-table"
      className="overflow-hidden border-border bg-card rounded-2xl shadow-xs"
    >
      {/* Sticky Column Header */}
      <div className="grid grid-cols-[44px_minmax(220px,2fr)_120px_130px_minmax(180px,1.5fr)_100px] items-center bg-muted/30 border-b border-border/80 px-4 py-3 text-xs font-semibold text-muted-foreground">
        <div>
          <button
            type="button"
            onClick={onToggleSelectAll}
            className="text-muted-foreground hover:text-primary transition-colors focus:outline-hidden"
            aria-label="Select all candidates"
          >
            {isAllSelected ? (
              <CheckSquare className="w-4 h-4 text-primary" />
            ) : (
              <Square className="w-4 h-4" />
            )}
          </button>
        </div>
        <div>
          <button
            type="button"
            className="flex items-center gap-1.5 hover:text-foreground transition-colors"
            onClick={() => toggleSort("name")}
          >
            Candidate Profile
            <ArrowUpDown className="w-3 h-3" />
          </button>
        </div>
        <div>
          <button
            type="button"
            className="flex items-center gap-1.5 hover:text-foreground transition-colors"
            onClick={() => toggleSort("score")}
          >
            AI Fit Score
            <ArrowUpDown className="w-3 h-3" />
          </button>
        </div>
        <div>Pipeline Stage</div>
        <div>Skills &amp; Exp</div>
        <div className="text-right">Actions</div>
      </div>

      {/* Virtualized Scroll Container */}
      {sortedCandidates.length === 0 ? (
        <div className="p-8 text-center text-xs text-muted-foreground">No candidates found.</div>
      ) : (
        <div
          ref={parentRef}
          data-testid="virtualized-scroll-viewport"
          className="max-h-[600px] overflow-auto"
        >
          <div
            style={{
              height: `${rowVirtualizer.getTotalSize()}px`,
              width: "100%",
              position: "relative",
            }}
          >
            {virtualRows.map((virtualRow) => {
              const cand = sortedCandidates[virtualRow.index];
              const isSelected = selectedIds.includes(cand.id);
              return (
                <div
                  key={cand.id}
                  data-index={virtualRow.index}
                  data-testid="virtual-candidate-row"
                  onClick={() => onPreview(cand)}
                  style={{
                    position: "absolute",
                    top: 0,
                    left: 0,
                    width: "100%",
                    height: `${virtualRow.size}px`,
                    transform: `translateY(${virtualRow.start}px)`,
                  }}
                  className="grid grid-cols-[44px_minmax(220px,2fr)_120px_130px_minmax(180px,1.5fr)_100px] items-center px-4 border-b border-border/60 text-xs hover:bg-muted/20 transition-colors cursor-pointer"
                >
                  <div>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onToggleSelect(cand.id);
                      }}
                      className="text-muted-foreground hover:text-primary focus:outline-hidden"
                      aria-label={`Select candidate ${cand.first_name}`}
                    >
                      {isSelected ? (
                        <CheckSquare className="w-4 h-4 text-primary" />
                      ) : (
                        <Square className="w-4 h-4" />
                      )}
                    </button>
                  </div>

                  <div className="flex items-center gap-3 min-w-0 pr-2">
                    <div className="w-8 h-8 rounded-lg bg-primary/10 text-primary font-bold flex items-center justify-center text-xs shrink-0">
                      {cand.first_name?.[0] || ""}
                      {cand.last_name?.[0] || ""}
                    </div>
                    <div className="min-w-0">
                      <p className="font-semibold text-foreground leading-tight truncate">
                        {cand.first_name} {cand.last_name}
                      </p>
                      <p className="text-[11px] text-muted-foreground leading-tight mt-0.5 truncate">
                        {cand.title} • {cand.company}
                      </p>
                    </div>
                  </div>

                  <div>
                    <Badge
                      variant="outline"
                      className="font-bold text-[10px] bg-primary/10 text-primary border-primary/20"
                    >
                      {cand.score}% Match
                    </Badge>
                  </div>

                  <div>
                    <span className="capitalize px-2 py-0.5 rounded-md bg-muted text-[11px] font-medium text-foreground">
                      {cand.status}
                    </span>
                  </div>

                  <div className="flex flex-wrap gap-1 overflow-hidden max-h-10 pr-2">
                    {cand.skills.slice(0, 3).map((skill) => (
                      <span
                        key={skill}
                        className="px-1.5 py-0.5 rounded bg-muted/60 text-[10px] text-muted-foreground"
                      >
                        {skill}
                      </span>
                    ))}
                    {cand.skills.length > 3 && (
                      <span className="px-1.5 py-0.5 rounded bg-muted/60 text-[10px] text-muted-foreground font-mono">
                        +{cand.skills.length - 3}
                      </span>
                    )}
                    <span className="text-[10px] text-muted-foreground ml-1 self-center">
                      ({cand.experience_years}y exp)
                    </span>
                  </div>

                  <div className="flex items-center justify-end">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="h-7 px-2 text-xs font-semibold gap-1 text-primary hover:bg-primary/10"
                      onClick={(e) => {
                        e.stopPropagation();
                        onPreview(cand);
                      }}
                    >
                      <Eye className="w-3.5 h-3.5" />
                      <span>Preview</span>
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Footer count strip */}
      <div className="flex items-center justify-between px-4 py-2.5 border-t border-border/80 bg-muted/10 text-[11px] text-muted-foreground">
        <span>
          Virtualized view — {sortedCandidates.length} candidate{sortedCandidates.length === 1 ? "" : "s"}
        </span>
        <span>Rendering {virtualRows.length} visible rows</span>
      </div>
    </Card>
  );
}
