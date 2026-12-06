"use client";

import React, { useEffect } from "react";
import { useEditor, EditorContent } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import Placeholder from "@tiptap/extension-placeholder";
import { Bold, Italic, List, ListOrdered, Undo2, Redo2 } from "lucide-react";
import { cn } from "@/lib/utils";

export interface RichTextEditorProps {
  value: string;
  onChange: (nextValue: string) => void;
  placeholder?: string;
  variables?: string[];
  ariaLabel?: string;
  minHeightClass?: string;
  className?: string;
}

function plainTextToHtml(text: string): string {
  const trimmed = (text || "").trim();
  if (!trimmed) return "";
  if (/<(p|ul|ol|li|strong|em|br)\b/i.test(trimmed)) return trimmed;
  return trimmed
    .split(/\n{2,}/)
    .map((para) => {
      const escaped = para
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/\n/g, "<br />");
      return `<p>${escaped}</p>`;
    })
    .join("");
}

/**
 * Client-only Tiptap rich-text editor (loaded via next/dynamic ssr: false).
 * Emits clean paragraph-separated plain text so outreach emails and JDs remain
 * clean across Gmail/Resend plain-text delivery and backend API schemas.
 */
export function RichTextEditor({
  value,
  onChange,
  placeholder = "Start typing...",
  variables = [],
  ariaLabel = "Rich text editor",
  minHeightClass = "min-h-[140px]",
  className,
}: RichTextEditorProps) {
  const editor = useEditor({
    immediatelyRender: false,
    extensions: [
      StarterKit,
      Placeholder.configure({ placeholder }),
    ],
    content: plainTextToHtml(value),
    editorProps: {
      attributes: {
        role: "textbox",
        "aria-multiline": "true",
        "aria-label": ariaLabel,
        class: cn(
          "prose prose-sm dark:prose-invert max-w-none focus:outline-none px-3.5 py-2.5 text-xs text-foreground leading-relaxed",
          "[&_ul]:list-disc [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:pl-5 [&_p]:my-1.5",
          minHeightClass
        ),
      },
    },
    onUpdate: ({ editor: ed }) => {
      onChange(ed.getText({ blockSeparator: "\n\n" }));
    },
  });

  useEffect(() => {
    if (!editor) return;
    const currentText = editor.getText({ blockSeparator: "\n\n" });
    if (value !== currentText && !editor.isFocused) {
      editor.commands.setContent(plainTextToHtml(value), { emitUpdate: false });
    }
  }, [value, editor]);

  if (!editor) {
    return (
      <div className={cn("rounded-xl border border-border bg-muted/20 p-4 text-xs text-muted-foreground", minHeightClass)}>
        Loading rich editor...
      </div>
    );
  }

  const insertVariable = (variable: string) => {
    editor.chain().focus().insertContent(`{{${variable}}} `).run();
  };

  return (
    <div
      data-testid="tiptap-rich-editor"
      className={cn(
        "rounded-xl border border-border bg-background overflow-hidden focus-within:ring-2 focus-within:ring-primary/30 transition-shadow",
        className
      )}
    >
      {/* Formatting Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted/30 px-2.5 py-1.5">
        <div className="flex items-center gap-0.5">
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleBold().run()}
            aria-label="Bold"
            className={cn(
              "p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted transition-colors",
              editor.isActive("bold") && "bg-primary/15 text-primary"
            )}
          >
            <Bold className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleItalic().run()}
            aria-label="Italic"
            className={cn(
              "p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted transition-colors",
              editor.isActive("italic") && "bg-primary/15 text-primary"
            )}
          >
            <Italic className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleBulletList().run()}
            aria-label="Bullet list"
            className={cn(
              "p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted transition-colors",
              editor.isActive("bulletList") && "bg-primary/15 text-primary"
            )}
          >
            <List className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleOrderedList().run()}
            aria-label="Numbered list"
            className={cn(
              "p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted transition-colors",
              editor.isActive("orderedList") && "bg-primary/15 text-primary"
            )}
          >
            <ListOrdered className="w-3.5 h-3.5" />
          </button>
          <span className="mx-1 h-4 w-px bg-border" />
          <button
            type="button"
            onClick={() => editor.chain().focus().undo().run()}
            disabled={!editor.can().undo()}
            aria-label="Undo"
            className="p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-40 transition-colors"
          >
            <Undo2 className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().redo().run()}
            disabled={!editor.can().redo()}
            aria-label="Redo"
            className="p-1.5 rounded-md text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-40 transition-colors"
          >
            <Redo2 className="w-3.5 h-3.5" />
          </button>
        </div>

        {variables.length > 0 && (
          <div className="flex flex-wrap items-center gap-1">
            {variables.map((v) => (
              <button
                key={v}
                type="button"
                onClick={() => insertVariable(v)}
                className="px-2 py-0.5 rounded-md bg-primary/10 hover:bg-primary/20 text-primary text-[10px] font-mono font-semibold transition-colors"
              >
                {`{{${v}}}`}
              </button>
            ))}
          </div>
        )}
      </div>

      <EditorContent editor={editor} />
    </div>
  );
}

export default RichTextEditor;
