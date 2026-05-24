/**
 * Doc editor with AI operations and persistent version control.
 * Powered by Tiptap (ProseMirror) 鈥?replaces the previous Quill-based editor.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useEditor, EditorContent } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import { Underline } from '@tiptap/extension-underline';
import { TextAlign } from '@tiptap/extension-text-align';
import { TextStyle, FontFamily, FontSize, Color } from '@tiptap/extension-text-style';
import { Highlight } from '@tiptap/extension-highlight';
import { Image } from '@tiptap/extension-image';
import { Link } from '@tiptap/extension-link';
import { Table, TableRow, TableHeader, TableCell } from '@tiptap/extension-table';
import { Placeholder } from '@tiptap/extension-placeholder';
import { Button, Dropdown, Input, Modal, Spin, Tag, message } from 'antd';
import {
    SendOutlined,
    UploadOutlined,
    DownloadOutlined,
    ClearOutlined,
    ThunderboltOutlined,
    FileWordOutlined,
    SaveOutlined,
    ReloadOutlined,
    PictureOutlined,
    PaperClipOutlined,
    BoldOutlined,
    ItalicOutlined,
    UnderlineOutlined,
    StrikethroughOutlined,
    OrderedListOutlined,
    UnorderedListOutlined,
    AlignLeftOutlined,
    AlignCenterOutlined,
    AlignRightOutlined,
    UndoOutlined,
    RedoOutlined,
    FontColorsOutlined,
    BgColorsOutlined,
    MoreOutlined,
} from '@ant-design/icons';
import * as api from './api';

/* 鈹€鈹€鈹€ helpers 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

const EXAMPLE_COMMANDS = [
    { label: '把标题加粗居中', capability: 'local', hint: '本地格式化，直接执行' },
    { label: '将全文中的数字标红', capability: 'local', hint: '本地格式化，直接执行' },
    { label: '把第一段改成宋体14号', capability: 'local', hint: '本地格式化，直接执行' },
    { label: '在文末添加总结', capability: 'ai', hint: 'AI 语义操作，长文建议先选中段落' },
    { label: '提取文中所有金额', capability: 'ai', hint: '结果会显示在右下独立窗口' },
    { label: '将内容翻译成英文', capability: 'ai', hint: '结果会显示在右下独立窗口' },
];

const EDITOR_DOC_STORAGE_KEY = 'docfusion_editor_document_id';
const DOC_EDITOR_SIDEBAR_WIDTH_STORAGE_KEY = 'docfusion_doc_editor_sidebar_width';
const MAX_INLINE_IMAGE_BYTES = 5 * 1024 * 1024;
const MAX_INLINE_ATTACHMENT_BYTES = 8 * 1024 * 1024;
const DOC_EDITOR_DEFAULT_SIDEBAR_WIDTH = 460;
const DOC_EDITOR_MIN_SIDEBAR_WIDTH = 360;
const DOC_EDITOR_MAX_SIDEBAR_WIDTH = 620;
const DOC_EDITOR_MIN_MAIN_WIDTH = 560;
const DOC_EDITOR_DESKTOP_MIN_WIDTH = 1024;
const DOC_EDITOR_IMPORT_ACCEPT = '.docx,.doc,.txt,.md,.pdf';

function getSourceFormatLabel(sourceFormat) {
    const format = String(sourceFormat || '').toLowerCase();
    if (format === 'txt') return 'TXT';
    if (format === 'md') return 'Markdown';
    if (format === 'pdf') return 'PDF';
    if (format === 'docx' || format === 'doc') return 'Word';
    return '文档';
}

function getEditingModeLabel(editingMode) {
    const mode = String(editingMode || '').toLowerCase();
    if (mode === 'preserve') return '原格式优先';
    if (mode === 'free') return '自由排版';
    if (mode === 'plain') return '纯文本';
    return '完整编辑';
}

function getDocExportFormat(sourceFormat, editingMode) {
    const format = String(sourceFormat || '').toLowerCase();
    const mode = String(editingMode || '').toLowerCase();
    if (format === 'txt') return 'txt';
    if (format === 'md') return 'md';
    if (format === 'pdf') return mode === 'preserve' ? 'pdf' : 'docx';
    if (format === 'doc' || format === 'docx') return 'docx';
    return mode === 'preserve' ? format : 'docx';
}

function getPdfAnnotationTypeLabel(kind) {
    if (kind === 'highlight') return '高亮';
    if (kind === 'free_text') return '自由文本';
    return '批注';
}

function buildMarkdownExportNotice(headers = {}) {
    const conflictItems = parseNoticeItems(headers['x-docfusion-markdown-conflicts']);
    const preserve = headers['x-docfusion-markdown-preserve'];
    const rewritten = Number(headers['x-docfusion-markdown-rewritten-blocks'] || 0);
    const preserved = Number(headers['x-docfusion-markdown-preserved-blocks'] || 0);
    const conflictCount = Number(headers['x-docfusion-markdown-conflict-count'] || 0);
    if (!preserve && !rewritten && !conflictCount) return null;
    const ok = preserve === '1' && conflictCount === 0;
    return {
        level: ok ? 'success' : 'warning',
        title: ok ? 'Markdown 保真导出完成' : 'Markdown 导出已部分重写',
        html: `
            <div class="doc-generated-summary">${ok ? '本次导出保持了原 Markdown 的主写法结构。' : '检测到结构变化，部分块已按新语义重写。'}</div>
            <div class="doc-generated-list">
                <div class="doc-generated-item">
                    <div class="doc-generated-item-head"><strong>导出摘要</strong><span>${ok ? '保真' : '提示'}</span></div>
                    <p>保留块：${preserved}，重写块：${rewritten}，冲突提示：${conflictCount}</p>
                    ${conflictItems.length ? `<p>${conflictItems.join('；')}</p>` : ''}
                </div>
            </div>
        `,
    };
}

function buildPdfExportNotice(headers = {}) {
    const warningItems = parseNoticeItems(headers['x-docfusion-pdf-warnings']);
    const applied = Number(headers['x-docfusion-pdf-applied'] || 0);
    const warningCount = Number(headers['x-docfusion-pdf-warning-count'] || 0);
    if (!applied && !warningCount) return null;
    return {
        level: warningCount > 0 ? 'warning' : 'success',
        title: warningCount > 0 ? 'PDF 批注导出完成，含提示' : 'PDF 批注导出完成',
        html: `
            <div class="doc-generated-summary">${warningCount > 0 ? 'PDF 已导出，但有部分批注未能精确落位。' : 'PDF 保真导出成功，批注已叠加到原文件。'}</div>
            <div class="doc-generated-list">
                <div class="doc-generated-item">
                    <div class="doc-generated-item-head"><strong>导出摘要</strong><span>${applied} 条已应用</span></div>
                    ${warningCount > 0 ? `<p>提示 ${warningCount} 条：${warningItems.join('；')}</p>` : '<p>没有发现冲突或落位问题。</p>'}
                </div>
            </div>
        `,
    };
}

function parseNoticeItems(rawValue) {
    const raw = String(rawValue || '').trim();
    if (!raw) return [];
    try {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {
            return parsed.map(item => String(item || '').trim()).filter(Boolean);
        }
    } catch (error) {
        // Fall back to plain text below.
    }
    return [raw];
}

function buildEditorPolicy(sourceFormat, editingMode) {
    const format = String(sourceFormat || '').toLowerCase();
    const mode = String(editingMode || '').toLowerCase();
    const full = {
        readOnly: false,
        heading: true,
        bold: true,
        italic: true,
        underline: true,
        strike: true,
        colors: true,
        align: true,
        lists: true,
        blockquote: true,
        inserts: true,
        aiOps: true,
    };

    if (format === 'txt' || mode === 'plain') {
        return {
            ...full,
            heading: false,
            bold: false,
            italic: false,
            underline: false,
            strike: false,
            colors: false,
            align: false,
            lists: false,
            blockquote: false,
            inserts: false,
        };
    }

    if (format === 'md') {
        return {
            ...full,
            underline: false,
            strike: false,
            colors: false,
            align: false,
            inserts: false,
        };
    }

    if (format === 'pdf' && mode === 'preserve') {
        return {
            ...full,
            readOnly: true,
            heading: false,
            bold: false,
            italic: false,
            underline: false,
            strike: false,
            colors: false,
            align: false,
            lists: false,
            blockquote: false,
            inserts: false,
            aiOps: false,
        };
    }

    return full;
}

function normalizeDocxFilename(filename) {
    const raw = String(filename || '').trim();
    const cleaned = raw.replace(/[<>:"/\\|?*\u0000-\u001F]+/g, '_').trim().replace(/^\.+|\.+$/g, '');
    const normalized = cleaned || 'document';
    const match = normalized.match(/^(.*?)(\.[^./\\]+)?$/);
    const stem = String(match?.[1] || 'document').trim() || 'document';
    return `${stem}.docx`;
}

function getCapabilityTagColor(capability) {
    return capability === 'local' ? 'blue' : 'gold';
}

function clampDocEditorSidebarWidth(width) {
    if (typeof window === 'undefined') {
        return Math.max(
            DOC_EDITOR_MIN_SIDEBAR_WIDTH,
            Math.min(DOC_EDITOR_MAX_SIDEBAR_WIDTH, Number(width) || DOC_EDITOR_DEFAULT_SIDEBAR_WIDTH),
        );
    }

    const viewportMax = window.innerWidth - DOC_EDITOR_MIN_MAIN_WIDTH;
    const safeMax = Math.max(DOC_EDITOR_MIN_SIDEBAR_WIDTH, Math.min(DOC_EDITOR_MAX_SIDEBAR_WIDTH, viewportMax));
    return Math.max(
        DOC_EDITOR_MIN_SIDEBAR_WIDTH,
        Math.min(safeMax, Number(width) || DOC_EDITOR_DEFAULT_SIDEBAR_WIDTH),
    );
}

function getRouteLabel(route) {
    if (route === 'local_format') return '本地格式';
    if (route === 'llm_patch') return 'AI Patch';
    if (route === 'full_rewrite') return 'AI 整文';
    return '';
}

function getDocOpPhaseLabel(progress) {
    const phase = String(progress?.phase || 'queued');
    if (phase === 'queued') return '已排队';
    if (phase === 'dispatching') return '任务分派中';
    if (phase === 'translating') return '执行中';
    if (phase === 'finalizing') return '结果整理中';
    if (phase === 'completed') return '已完成';
    if (phase === 'failed') return '失败';
    return '处理中';
}

function getDocOpProgressPercent(progress) {
    const phase = String(progress?.phase || 'queued');
    const totalSegments = Number(progress?.total_segments || 0);
    const completedSegments = Number(progress?.completed_segments || 0);
    const totalBatches = Number(progress?.total_batches || 0);
    const value = Number(progress?.percentage);
    if (Number.isFinite(value) && value > 0) {
        return Math.max(0, Math.min(100, Math.round(value * 100)));
    }
    if (phase === 'completed') return 100;
    if (phase === 'finalizing') return 97;
    if (phase === 'translating') {
        if (totalSegments > 0 && completedSegments > 0) {
            return Math.max(18, Math.min(94, Math.round((0.18 + (completedSegments / totalSegments) * 0.76) * 100)));
        }
        return totalBatches > 0 ? 18 : 12;
    }
    if (phase === 'dispatching') return totalBatches > 0 ? 12 : 8;
    if (phase === 'queued') return (totalSegments > 0 || totalBatches > 0) ? 6 : 3;
    return 0;
}

function formatDocOpProgress(progress) {
    if (!progress) return '';
    const parts = [];
    const completedSegments = Number(progress.completed_segments || 0);
    const totalSegments = Number(progress.total_segments || 0);
    const completedBatches = Number(progress.completed_batches || 0);
    const totalBatches = Number(progress.total_batches || 0);
    const cacheHits = Number(progress.cache_hits || 0);
    const llmCalls = Number(progress.llm_calls || 0);
    const elapsedSeconds = Number(progress.elapsed_seconds || 0);

    if (totalSegments > 0) parts.push(`段落 ${completedSegments}/${totalSegments}`);
    if (totalBatches > 0) parts.push(`批次 ${completedBatches}/${totalBatches}`);
    if (cacheHits > 0) parts.push(`缓存 ${cacheHits}`);
    if (llmCalls > 0) parts.push(`请求 ${llmCalls}`);
    if (elapsedSeconds > 0) parts.push(`耗时 ${elapsedSeconds < 10 ? elapsedSeconds.toFixed(1) : elapsedSeconds.toFixed(0)}s`);
    return parts.join(' / ');
}

function buildFallbackProgress(message = '正在准备内容') {
    return {
        phase: 'queued',
        message,
        completed_batches: 0,
        total_batches: 0,
        completed_segments: 0,
        total_segments: 0,
        cache_hits: 0,
        cache_misses: 0,
        llm_calls: 0,
        percentage: 0.06,
        elapsed_seconds: 0,
    };
}

function formatBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function getFileExtension(filename) {
    const ext = String(filename || '').split('.').pop() || '';
    return ext ? ext.slice(0, 6).toUpperCase() : 'FILE';
}

function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = () => reject(reader.error || new Error('Failed to read file'));
        reader.readAsDataURL(file);
    });
}


/* 鈹€鈹€鈹€ Custom Image extension (preserves inline images) 鈹€鈹€鈹€鈹€鈹€ */
const CustomImage = Image.extend({
    addAttributes() {
        return {
            ...this.parent?.(),
            style: {
                default: null,
                parseHTML: el => el.getAttribute('style'),
                renderHTML: attrs => {
                    if (!attrs.style) return {};
                    return { style: attrs.style };
                },
            },
            class: {
                default: null,
                parseHTML: el => el.getAttribute('class'),
                renderHTML: attrs => {
                    if (!attrs.class) return {};
                    return { class: attrs.class };
                },
            },
            width: {
                default: null,
                parseHTML: el => el.getAttribute('width'),
                renderHTML: attrs => {
                    if (!attrs.width) return {};
                    return { width: attrs.width };
                },
            },
        };
    },
    // Allow inline rendering for small character-replacement images
    inline: true,
    group: 'inline',
});

/* 鈹€鈹€鈹€ Tiptap Toolbar Component 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */
function EditorToolbar({ editor, policy }) {
    if (!editor) return null;
    const currentPolicy = policy || buildEditorPolicy('', '');

    const btnStyle = (isActive, disabled = false) => ({
        padding: '4px 8px',
        border: '1px solid var(--border)',
        borderRadius: 6,
        cursor: disabled ? 'not-allowed' : 'pointer',
        background: isActive ? 'var(--primary)' : 'transparent',
        color: isActive ? '#fff' : 'var(--text)',
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        minWidth: 28,
        height: 28,
        fontSize: 14,
        transition: 'all 0.15s',
        opacity: disabled ? 0.45 : 1,
    });

    const run = (enabled, action) => {
        if (!enabled) return;
        action();
    };

    const Separator = () => <span style={{ width: 1, height: 20, background: 'var(--border)', margin: '0 4px' }} />;

    return (
        <div className="tiptap-toolbar" style={{ display: 'flex', flexWrap: 'wrap', gap: 3, padding: '8px 12px', borderBottom: '1px solid var(--border)', background: 'var(--glass-bg)' }}>
            <button type="button" style={btnStyle(false)} onClick={() => editor.chain().focus().undo().run()} title="撤销">
                <UndoOutlined />
            </button>
            <button type="button" style={btnStyle(false)} onClick={() => editor.chain().focus().redo().run()} title="重做">
                <RedoOutlined />
            </button>

            <Separator />

            <select
                value={
                    editor.isActive('heading', { level: 1 }) ? '1' :
                    editor.isActive('heading', { level: 2 }) ? '2' :
                    editor.isActive('heading', { level: 3 }) ? '3' : '0'
                }
                onChange={e => {
                    if (!currentPolicy.heading) return;
                    const val = Number(e.target.value);
                    if (val === 0) editor.chain().focus().setParagraph().run();
                    else editor.chain().focus().toggleHeading({ level: val }).run();
                }}
                className="doc-editor-select"
                style={{ height: 28, fontSize: 12, padding: '2px 6px', minWidth: 80 }}
                disabled={!currentPolicy.heading}
            >
                <option value="0">正文</option>
                <option value="1">标题 1</option>
                <option value="2">标题 2</option>
                <option value="3">标题 3</option>
            </select>

            <Separator />

            <button type="button" style={btnStyle(editor.isActive('bold'), !currentPolicy.bold)} onClick={() => run(currentPolicy.bold, () => editor.chain().focus().toggleBold().run())} title="加粗" disabled={!currentPolicy.bold}>
                <BoldOutlined />
            </button>
            <button type="button" style={btnStyle(editor.isActive('italic'), !currentPolicy.italic)} onClick={() => run(currentPolicy.italic, () => editor.chain().focus().toggleItalic().run())} title="斜体" disabled={!currentPolicy.italic}>
                <ItalicOutlined />
            </button>
            <button type="button" style={btnStyle(editor.isActive('underline'), !currentPolicy.underline)} onClick={() => run(currentPolicy.underline, () => editor.chain().focus().toggleUnderline().run())} title="下划线" disabled={!currentPolicy.underline}>
                <UnderlineOutlined />
            </button>
            <button type="button" style={btnStyle(editor.isActive('strike'), !currentPolicy.strike)} onClick={() => run(currentPolicy.strike, () => editor.chain().focus().toggleStrike().run())} title="删除线" disabled={!currentPolicy.strike}>
                <StrikethroughOutlined />
            </button>

            <Separator />

            <label style={{ ...btnStyle(false, !currentPolicy.colors), position: 'relative', overflow: 'hidden' }} title="文字颜色">
                <FontColorsOutlined />
                <input
                    type="color"
                    style={{ position: 'absolute', opacity: 0, width: '100%', height: '100%', left: 0, top: 0, cursor: 'pointer' }}
                    onChange={e => run(currentPolicy.colors, () => editor.chain().focus().setColor(e.target.value).run())}
                    disabled={!currentPolicy.colors}
                />
            </label>
            <label style={{ ...btnStyle(false, !currentPolicy.colors), position: 'relative', overflow: 'hidden' }} title="背景色">
                <BgColorsOutlined />
                <input
                    type="color"
                    style={{ position: 'absolute', opacity: 0, width: '100%', height: '100%', left: 0, top: 0, cursor: 'pointer' }}
                    onChange={e => run(currentPolicy.colors, () => editor.chain().focus().toggleHighlight({ color: e.target.value }).run())}
                    disabled={!currentPolicy.colors}
                />
            </label>

            <Separator />

            <button type="button" style={btnStyle(editor.isActive({ textAlign: 'left' }), !currentPolicy.align)} onClick={() => run(currentPolicy.align, () => editor.chain().focus().setTextAlign('left').run())} title="左对齐" disabled={!currentPolicy.align}>
                <AlignLeftOutlined />
            </button>
            <button type="button" style={btnStyle(editor.isActive({ textAlign: 'center' }), !currentPolicy.align)} onClick={() => run(currentPolicy.align, () => editor.chain().focus().setTextAlign('center').run())} title="居中" disabled={!currentPolicy.align}>
                <AlignCenterOutlined />
            </button>
            <button type="button" style={btnStyle(editor.isActive({ textAlign: 'right' }), !currentPolicy.align)} onClick={() => run(currentPolicy.align, () => editor.chain().focus().setTextAlign('right').run())} title="右对齐" disabled={!currentPolicy.align}>
                <AlignRightOutlined />
            </button>

            <Separator />

            <button type="button" style={btnStyle(editor.isActive('bulletList'), !currentPolicy.lists)} onClick={() => run(currentPolicy.lists, () => editor.chain().focus().toggleBulletList().run())} title="无序列表" disabled={!currentPolicy.lists}>
                <UnorderedListOutlined />
            </button>
            <button type="button" style={btnStyle(editor.isActive('orderedList'), !currentPolicy.lists)} onClick={() => run(currentPolicy.lists, () => editor.chain().focus().toggleOrderedList().run())} title="有序列表" disabled={!currentPolicy.lists}>
                <OrderedListOutlined />
            </button>
            <button type="button" style={btnStyle(editor.isActive('blockquote'), !currentPolicy.blockquote)} onClick={() => run(currentPolicy.blockquote, () => editor.chain().focus().toggleBlockquote().run())} title="引用" disabled={!currentPolicy.blockquote}>
                "
            </button>
        </div>
    );
}

/* 鈹€鈹€鈹€ Main DocEditor Component 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

export default function DocEditor() {
    const [editorHtml, setEditorHtml] = useState('');
    const [instruction, setInstruction] = useState('');
    const [executing, setExecuting] = useState(false);
    const [importing, setImporting] = useState(false);
    const [history, setHistory] = useState([]);
    const [docFilename, setDocFilename] = useState('');
    const [sourceFormat, setSourceFormat] = useState('docx');
    const [editingMode, setEditingMode] = useState('rich');
    const [sourceMetadata, setSourceMetadata] = useState({});
    const [exportFormatOverride, setExportFormatOverride] = useState('');
    const [pdfAnnotationKind, setPdfAnnotationKind] = useState('note');
    const [pdfNoteText, setPdfNoteText] = useState('');
    const [pdfNotePage, setPdfNotePage] = useState('1');
    const [pdfHighlightTarget, setPdfHighlightTarget] = useState('');
    const [pdfAnnotationColor, setPdfAnnotationColor] = useState('#facc15');
    const [editorDocumentId, setEditorDocumentId] = useState(null);
    const [versions, setVersions] = useState([]);
    const [versionsLoading, setVersionsLoading] = useState(false);
    const [manualNote, setManualNote] = useState('');
    const [diffFromId, setDiffFromId] = useState('');
    const [diffToId, setDiffToId] = useState('');
    const [diffContent, setDiffContent] = useState('');
    const [generatedResult, setGeneratedResult] = useState(null);
    const [isGeneratedResultModalOpen, setIsGeneratedResultModalOpen] = useState(false);
    const [versionPanelExpanded, setVersionPanelExpanded] = useState(false);
    const [activeJobId, setActiveJobId] = useState('');
    const [sidebarWidth, setSidebarWidth] = useState(() => {
        if (typeof window === 'undefined') return DOC_EDITOR_DEFAULT_SIDEBAR_WIDTH;
        const stored = Number(window.localStorage.getItem(DOC_EDITOR_SIDEBAR_WIDTH_STORAGE_KEY));
        return clampDocEditorSidebarWidth(stored || DOC_EDITOR_DEFAULT_SIDEBAR_WIDTH);
    });
    const [isSidebarResizing, setIsSidebarResizing] = useState(false);

    const fileInputRef = useRef(null);
    const imageInputRef = useRef(null);
    const attachmentInputRef = useRef(null);
    const jobEventSourceRef = useRef(null);
    const jobReconnectTimerRef = useRef(0);
    const sidebarResizeStateRef = useRef(null);

    // Track whether the HTML update is from an external source (import/AI/rollback)
    const externalHtmlRef = useRef('');
    const editorPolicy = useMemo(() => buildEditorPolicy(sourceFormat, editingMode), [sourceFormat, editingMode]);
    const pdfAnnotations = useMemo(() => (
        Array.isArray(sourceMetadata?.annotations) ? sourceMetadata.annotations : []
    ), [sourceMetadata]);

    const editor = useEditor({
        extensions: [
            StarterKit.configure({
                heading: { levels: [1, 2, 3] },
            }),
            Underline,
            TextAlign.configure({
                types: ['heading', 'paragraph'],
            }),
            TextStyle,
            FontSize,
            FontFamily,
            Color,
            Highlight.configure({ multicolor: true }),
            CustomImage.configure({
                HTMLAttributes: {},
                allowBase64: true,
            }),
            Link.configure({ openOnClick: false }),
            Table.configure({ resizable: true }),
            TableRow,
            TableHeader,
            TableCell,
            Placeholder.configure({
                placeholder: '在此编辑文档内容，或导入 Word 文档...',
            }),
        ],
        content: '',
        onUpdate: ({ editor: ed }) => {
            const html = ed.getHTML();
            setEditorHtml(html);
        },
    });

    // Sync external HTML changes into the editor
    useEffect(() => {
        if (!editor || !externalHtmlRef.current) return;
        const newHtml = externalHtmlRef.current;
        externalHtmlRef.current = '';
        editor.commands.setContent(newHtml, false);
    }, [editor, editorHtml]);

    useEffect(() => {
        if (!editor) return;
        editor.setEditable(!editorPolicy.readOnly);
    }, [editor, editorPolicy.readOnly]);

    const setEditorContent = useCallback((html) => {
        setEditorHtml(html);
        externalHtmlRef.current = html;
    }, []);

    const syncEditorDocumentMeta = useCallback((doc) => {
        if (!doc) return;
        setSourceFormat(doc.source_format || 'docx');
        setEditingMode(doc.editing_mode || 'rich');
        setSourceMetadata(doc.source_metadata || {});
        setExportFormatOverride('');
        setPdfAnnotationKind('note');
        setPdfNotePage('1');
        setPdfNoteText('');
        setPdfHighlightTarget('');
        setPdfAnnotationColor('#facc15');
    }, []);

    /* 鈹€鈹€鈹€ Version management 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

    const loadVersions = useCallback(async (docId) => {
        if (!docId) return;
        setVersionsLoading(true);
        try {
            const res = await api.getEditorVersions(docId);
            const list = res.data.data || [];
            setVersions(list);
            if (list.length >= 2) {
                setDiffToId(String(list[0].id));
                setDiffFromId(String(list[1].id));
            } else if (list.length === 1) {
                setDiffToId(String(list[0].id));
                setDiffFromId(String(list[0].id));
            } else {
                setDiffToId('');
                setDiffFromId('');
            }
        } catch (e) {
            message.error('加载版本失败: ' + (e.response?.data?.detail || e.message));
        } finally {
            setVersionsLoading(false);
        }
    }, []);

    const patchHistoryItem = useCallback((jobId, patch) => {
        setHistory(prev => prev.map(item => (item.jobId === jobId ? { ...item, ...patch } : item)));
    }, []);

    const showGeneratedResult = useCallback((nextResult) => {
        setGeneratedResult(nextResult);
        setIsGeneratedResultModalOpen(true);
    }, []);

    const handleClearGeneratedResult = useCallback(() => {
        setGeneratedResult(null);
        setIsGeneratedResultModalOpen(false);
    }, []);

    const closeJobStream = useCallback(() => {
        if (jobReconnectTimerRef.current) {
            window.clearTimeout(jobReconnectTimerRef.current);
            jobReconnectTimerRef.current = 0;
        }
        if (jobEventSourceRef.current) {
            jobEventSourceRef.current.close();
            jobEventSourceRef.current = null;
        }
    }, []);

    useEffect(() => () => {
        closeJobStream();
    }, [closeJobStream]);

    const stopSidebarResize = useCallback(() => {
        const resizeState = sidebarResizeStateRef.current;
        if (!resizeState) return;
        window.removeEventListener('pointermove', resizeState.onPointerMove);
        window.removeEventListener('pointerup', resizeState.onPointerUp);
        window.removeEventListener('pointercancel', resizeState.onPointerUp);
        document.body.classList.remove('doc-editor-is-resizing');
        sidebarResizeStateRef.current = null;
        setIsSidebarResizing(false);
    }, []);

    useEffect(() => () => {
        stopSidebarResize();
    }, [stopSidebarResize]);

    useEffect(() => {
        if (typeof window === 'undefined') return;
        window.localStorage.setItem(
            DOC_EDITOR_SIDEBAR_WIDTH_STORAGE_KEY,
            String(clampDocEditorSidebarWidth(sidebarWidth)),
        );
    }, [sidebarWidth]);

    useEffect(() => {
        if (typeof window === 'undefined') return undefined;
        const handleResize = () => {
            setSidebarWidth((prev) => clampDocEditorSidebarWidth(prev));
        };
        window.addEventListener('resize', handleResize);
        return () => window.removeEventListener('resize', handleResize);
    }, []);

    const handleSidebarResizeStart = useCallback((event) => {
        if (typeof window === 'undefined' || window.innerWidth <= DOC_EDITOR_DESKTOP_MIN_WIDTH) return;
        event.preventDefault();
        event.stopPropagation();
        event.currentTarget?.setPointerCapture?.(event.pointerId);
        stopSidebarResize();

        const onPointerMove = (moveEvent) => {
            const nextWidth = clampDocEditorSidebarWidth(window.innerWidth - moveEvent.clientX);
            setSidebarWidth(nextWidth);
        };

        const onPointerUp = () => {
            stopSidebarResize();
        };

        sidebarResizeStateRef.current = { onPointerMove, onPointerUp };
        document.body.classList.add('doc-editor-is-resizing');
        setIsSidebarResizing(true);
        window.addEventListener('pointermove', onPointerMove);
        window.addEventListener('pointerup', onPointerUp);
        window.addEventListener('pointercancel', onPointerUp);
    }, [stopSidebarResize]);

    const syncProcessingJobState = useCallback((jobId, job, executedInstruction) => {
        const progress = job.progress || buildFallbackProgress(job.user_hint || '正在准备内容');
        patchHistoryItem(jobId, {
            status: 'processing',
            route: job.route || '',
            progress,
            detail: progress?.message || job.user_hint || '任务已转后台处理，完成后会自动刷新结果。',
        });
        if ((job.result_mode || 'document') === 'side_panel') {
            setGeneratedResult(prev => ({
                title: job.result_title || prev?.title || '生成结果',
                html: job.result_html || prev?.html || '<div class="doc-generated-summary">正在后台生成内容，完成后会自动显示在这里。</div>',
                instruction: executedInstruction,
                route: job.route || prev?.route || '',
                time: prev?.time || new Date().toLocaleTimeString(),
                progress,
                isProcessing: true,
                jobId,
            }));
        }
    }, [patchHistoryItem]);

    const applyExecutionData = useCallback(async (data, executedInstruction, historyOptions = null) => {
        closeJobStream();
        setActiveJobId('');
        const resultMode = data.result_mode || 'document';
        const writesToDocument = resultMode !== 'side_panel';
        if (writesToDocument) {
            setEditorContent(data.html);
        } else {
            showGeneratedResult({
                title: data.result_title || '生成结果',
                html: data.result_html || '',
                instruction: executedInstruction,
                route: data.route || '',
                time: new Date().toLocaleTimeString(),
                progress: null,
                isProcessing: false,
            });
        }

        if (historyOptions?.jobId) {
            patchHistoryItem(historyOptions.jobId, {
                status: 'success',
                duration: data.duration,
                route: data.route || '',
                progress: null,
                detail: writesToDocument
                    ? (data.user_hint || data.reason || '')
                    : (data.user_hint || '结果已显示在右侧固定结果窗，原文未改动。'),
            });
        } else {
            setHistory(prev => [{
                instruction: executedInstruction,
                duration: data.duration,
                time: new Date().toLocaleTimeString(),
                status: 'success',
                route: data.route || '',
                progress: null,
                detail: writesToDocument
                    ? (data.user_hint || data.reason || '')
                    : (data.user_hint || '结果已显示在右侧固定结果窗，原文未改动。'),
            }, ...prev]);
        }

        if (data.editor_document_id) {
            setEditorDocumentId(data.editor_document_id);
            window.localStorage.setItem(EDITOR_DOC_STORAGE_KEY, String(data.editor_document_id));
            if (writesToDocument && data.version) {
                await loadVersions(data.editor_document_id);
            }
        }

        const routeLabel = getRouteLabel(data.route);
        message.success(routeLabel ? `操作完成 (${routeLabel}, ${data.duration}s)` : `操作完成 (${data.duration}s)`);
    }, [closeJobStream, loadVersions, patchHistoryItem, setEditorContent, showGeneratedResult]);

    const pollDocOpJob = useCallback(async (jobId, executedInstruction) => {
        setActiveJobId(jobId);
        let consecutiveFailures = 0;
        while (true) {
            try {
                const res = await api.getDocOpJob(jobId);
                const job = res.data?.data || {};
                consecutiveFailures = 0;
                if (job.status === 'processing') {
                    syncProcessingJobState(jobId, job, executedInstruction);
                    await new Promise(resolve => window.setTimeout(resolve, 1000));
                    continue;
                }
                if (job.status === 'success' && job.result) {
                    await applyExecutionData(job.result, executedInstruction, { jobId });
                } else {
                    const detail = job.error || '后台任务执行失败';
                    patchHistoryItem(jobId, { status: 'error', detail, progress: null });
                    setGeneratedResult(prev => (prev?.jobId === jobId ? { ...prev, isProcessing: false, progress: null } : prev));
                    setActiveJobId('');
                    message.error('操作失败: ' + detail);
                }
                break;
            } catch (error) {
                consecutiveFailures += 1;
                const detail = error.response?.data?.detail || error.message || 'connection error';
                if (consecutiveFailures <= 6) {
                    patchHistoryItem(jobId, {
                        status: 'processing',
                        detail: `连接异常，正在重试 (${consecutiveFailures}/6)：${detail}`,
                    });
                    setGeneratedResult(prev => (
                        prev?.jobId === jobId
                            ? {
                                ...prev,
                                isProcessing: true,
                                progress: prev.progress || buildFallbackProgress('连接中断，正在重连...'),
                            }
                            : prev
                    ));
                    await new Promise(resolve => window.setTimeout(resolve, Math.min(4000, 800 * consecutiveFailures)));
                    continue;
                }
                patchHistoryItem(jobId, { status: 'error', detail: `后台任务查询失败: ${detail}`, progress: null });
                setGeneratedResult(prev => (prev?.jobId === jobId ? { ...prev, isProcessing: false, progress: null } : prev));
                setActiveJobId('');
                message.error('后台任务查询失败: ' + detail);
                break;
            }
        }
    }, [applyExecutionData, patchHistoryItem, syncProcessingJobState]);

    const streamDocOpJob = useCallback((jobId, executedInstruction, attempt = 0) => {
        setActiveJobId(jobId);
        closeJobStream();
        if (typeof window === 'undefined' || typeof window.EventSource === 'undefined') {
            void pollDocOpJob(jobId, executedInstruction);
            return;
        }

        const source = new window.EventSource(api.getDocOpJobEventsUrl(jobId));
        jobEventSourceRef.current = source;

        source.addEventListener('update', (event) => {
            let job = null;
            try {
                job = JSON.parse(event.data || '{}');
            } catch (error) {
                return;
            }
            if (!job) return;
            if (job.status === 'processing') {
                syncProcessingJobState(jobId, job, executedInstruction);
                return;
            }

            closeJobStream();
            if (job.status === 'success' && job.result) {
                void applyExecutionData(job.result, executedInstruction, { jobId });
                return;
            }

            const detail = job.error || '后台任务执行失败';
            patchHistoryItem(jobId, { status: 'error', detail, progress: null });
            setGeneratedResult(prev => (prev?.jobId === jobId ? { ...prev, isProcessing: false, progress: null } : prev));
            setActiveJobId('');
            message.error('操作失败: ' + detail);
        });

        source.onerror = () => {
            if (jobEventSourceRef.current !== source) return;
            source.close();
            jobEventSourceRef.current = null;
            if (attempt < 3) {
                patchHistoryItem(jobId, {
                    status: 'processing',
                    detail: `实时连接中断，正在重连 (${attempt + 1}/3)...`,
                });
                jobReconnectTimerRef.current = window.setTimeout(() => {
                    streamDocOpJob(jobId, executedInstruction, attempt + 1);
                }, 1200 * (attempt + 1));
                return;
            }
            void pollDocOpJob(jobId, executedInstruction);
        };
    }, [applyExecutionData, closeJobStream, patchHistoryItem, pollDocOpJob, syncProcessingJobState]);

    const initEditorDocument = useCallback(async () => {
        try {
            const stored = window.localStorage.getItem(EDITOR_DOC_STORAGE_KEY);
            const payload = stored ? { editor_document_id: Number(stored) } : {};
            const res = await api.openEditorDocument(payload);
            const doc = res.data.data;
            setEditorDocumentId(doc.id);
            setEditorContent(doc.current_html || '');
            setDocFilename(doc.source_filename || '');
            syncEditorDocumentMeta(doc);
            window.localStorage.setItem(EDITOR_DOC_STORAGE_KEY, String(doc.id));
            await loadVersions(doc.id);
        } catch (e) {
            message.error('初始化编辑器失败: ' + (e.response?.data?.detail || e.message));
        }
    }, [loadVersions, setEditorContent, syncEditorDocumentMeta]);

    useEffect(() => {
        initEditorDocument();
    }, [initEditorDocument]);

    /* 鈹€鈹€鈹€ Selection text 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

    const getSelectionText = useCallback(() => {
        if (!editor) return '';
        const { from, to, empty } = editor.state.selection;
        if (empty) return '';
        return editor.state.doc.textBetween(from, to, ' ').trim();
    }, [editor]);

    /* 鈹€鈹€鈹€ Image insertion 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

    const handleImageInsert = useCallback(async (e) => {
        const files = Array.from(e.target.files || []);
        e.target.value = '';
        if (!files.length || !editor) return;

        try {
            for (const file of files) {
                if (file.size > MAX_INLINE_IMAGE_BYTES) {
                    throw new Error(`${file.name} 超过 ${formatBytes(MAX_INLINE_IMAGE_BYTES)}，请压缩后再插入`);
                }
                const dataUrl = await readFileAsDataUrl(file);
                editor.chain().focus().setImage({ src: dataUrl }).run();
            }
        } catch (error) {
            message.error(error.message || '插入图片失败');
        }
    }, [editor]);

    /* 鈹€鈹€鈹€ Attachment insertion (raw HTML node) 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

    const handleAttachmentInsert = useCallback(async (e) => {
        const files = Array.from(e.target.files || []);
        e.target.value = '';
        if (!files.length || !editor) return;

        try {
            for (const file of files) {
                if (file.size > MAX_INLINE_ATTACHMENT_BYTES) {
                    throw new Error(`${file.name} 超过 ${formatBytes(MAX_INLINE_ATTACHMENT_BYTES)}，请压缩后再插入`);
                }
                const dataUrl = await readFileAsDataUrl(file);
                const ext = getFileExtension(file.name);
                const size = formatBytes(file.size);
                const attachmentHtml = `<div class="doc-attachment" contenteditable="false" data-url="${dataUrl}" data-file-name="${file.name}" data-mime-type="${file.type || 'application/octet-stream'}" data-file-size="${size}" data-file-ext="${ext}" title="${file.name}"><span class="doc-attachment-badge">${ext}</span><span class="doc-attachment-body"><strong>${file.name}</strong><small>${file.type || ''} · ${size}</small></span></div>`;
                editor.chain().focus().insertContent(attachmentHtml).run();
            }
        } catch (error) {
            message.error(error.message || '插入附件失败');
        }
    }, [editor]);

    /* 鈹€鈹€鈹€ Attachment click download 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

    useEffect(() => {
        const handleAttachmentClick = (event) => {
            const attachment = event.target?.closest?.('.doc-attachment');
            if (!attachment?.dataset?.url) return;
            event.preventDefault();
            const link = document.createElement('a');
            link.href = attachment.dataset.url;
            link.download = attachment.dataset.fileName || 'attachment';
            link.rel = 'noopener noreferrer';
            link.click();
        };
        document.addEventListener('click', handleAttachmentClick);
        return () => document.removeEventListener('click', handleAttachmentClick);
    }, []);

    /* 鈹€鈹€鈹€ AI execution 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

    const handleExecute = useCallback(async () => {
        if (!instruction.trim() || !editorHtml.trim()) {
            message.warning('请先输入文档内容和操作指令');
            return;
        }
        const executedInstruction = instruction.trim();
        setExecuting(true);
        const selectionText = getSelectionText();
        try {
            const res = await api.executeDocOp(executedInstruction, editorHtml, selectionText, editorDocumentId);
            const data = res.data.data;
            if (data.status === 'processing' && data.job_id) {
                if ((data.result_mode || 'document') === 'side_panel') {
                    const queuedProgress = data.progress || buildFallbackProgress(data.user_hint || '正在准备内容');
                    showGeneratedResult({
                        title: data.result_title || '生成结果',
                        html: data.result_html || '<div class="doc-generated-summary">正在后台生成内容，完成后会自动显示在这里。</div>',
                        instruction: executedInstruction,
                        route: data.route || '',
                        time: new Date().toLocaleTimeString(),
                        progress: queuedProgress,
                        isProcessing: true,
                        jobId: data.job_id,
                    });
                }
                setHistory(prev => [{
                    jobId: data.job_id,
                    instruction: executedInstruction,
                    duration: 0,
                    time: new Date().toLocaleTimeString(),
                    status: 'processing',
                    route: data.route || '',
                    progress: data.progress || buildFallbackProgress(data.user_hint || '正在准备内容'),
                    detail: data.user_hint || '任务已转后台处理，完成后会自动刷新结果。',
                }, ...prev]);
                setInstruction('');
                message.info('长操作已转后台处理，完成后会自动显示结果。');
                window.setTimeout(() => {
                    streamDocOpJob(data.job_id, executedInstruction);
                }, 0);
                return;
            }
            await applyExecutionData(data, executedInstruction);
            setInstruction('');
        } catch (e) {
            const detail = e.response?.data?.detail || e.message;
            message.error('操作失败: ' + detail);
            setHistory(prev => [{
                instruction: executedInstruction,
                duration: 0,
                time: new Date().toLocaleTimeString(),
                status: 'error',
                progress: null,
                detail,
            }, ...prev]);
        } finally {
            setExecuting(false);
        }
    }, [instruction, editorHtml, editorDocumentId, getSelectionText, applyExecutionData, showGeneratedResult, streamDocOpJob]);

    /* 鈹€鈹€鈹€ Import / Export 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

    const handleImport = useCallback(async (e) => {
        const file = e.target.files?.[0];
        if (!file) return;
        setImporting(true);
        try {
            const res = await api.importEditorFile(file);
            const data = res.data.data;
            setEditorContent(data.html || '');
            setDocFilename(data.filename || file.name);
            syncEditorDocumentMeta(data.editor_document || {});
            handleClearGeneratedResult();
            if (data.editor_document_id) {
                setEditorDocumentId(data.editor_document_id);
                window.localStorage.setItem(EDITOR_DOC_STORAGE_KEY, String(data.editor_document_id));
                await loadVersions(data.editor_document_id);
            }
            setDiffContent('');
            message.success(`已导入 ${file.name}`);
        } catch (err) {
            message.error('导入失败: ' + (err.response?.data?.detail || err.message));
        } finally {
            setImporting(false);
        }
        e.target.value = '';
    }, [handleClearGeneratedResult, loadVersions, setEditorContent, syncEditorDocumentMeta]);

    const handleExport = useCallback(async () => {
        if (!editorHtml.trim()) {
            message.warning('文档内容为空');
            return;
        }
        try {
            const targetFormat = exportFormatOverride || getDocExportFormat(sourceFormat, editingMode);
            const filename = docFilename || 'document';
            const res = await api.exportEditorFile(editorHtml, filename, editorDocumentId, targetFormat, pdfAnnotations);
            const blob = new Blob([res.data], {
                type: res.headers?.['content-type'] || 'application/octet-stream',
            });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            const downloadName = (() => {
                if (targetFormat === 'docx') return normalizeDocxFilename(filename || 'document.docx');
                if (targetFormat === 'md') return `${String(filename).replace(/\.[^.]+$/, '') || 'document'}.md`;
                if (targetFormat === 'txt') return `${String(filename).replace(/\.[^.]+$/, '') || 'document'}.txt`;
                if (targetFormat === 'pdf') return `${String(filename).replace(/\.[^.]+$/, '') || 'document'}.pdf`;
                return filename || 'document';
            })();
            a.download = downloadName;
            a.click();
            URL.revokeObjectURL(url);
            const markdownNotice = targetFormat === 'md' ? buildMarkdownExportNotice(res.headers || {}) : null;
            const pdfNotice = targetFormat === 'pdf' ? buildPdfExportNotice(res.headers || {}) : null;
            const exportNotice = markdownNotice || pdfNotice;
            if (exportNotice) {
                showGeneratedResult({
                    title: exportNotice.title,
                    html: exportNotice.html,
                    instruction: `${targetFormat.toUpperCase()} 导出`,
                    route: '',
                    time: new Date().toLocaleTimeString(),
                    progress: null,
                    isProcessing: false,
                });
                if (exportNotice.level === 'warning') {
                    message.warning(exportNotice.title);
                }
            }
            message.success(`已导出 ${targetFormat.toUpperCase()}`);
        } catch (e) {
            message.error('导出失败: ' + (e.response?.data?.detail || e.message));
        }
    }, [docFilename, editorDocumentId, editingMode, editorHtml, exportFormatOverride, pdfAnnotations, showGeneratedResult, sourceFormat]);

    const currentExportFormat = exportFormatOverride || getDocExportFormat(sourceFormat, editingMode);

    /* 鈹€鈹€鈹€ Version management handlers 鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€鈹€ */

    const handleManualSave = useCallback(async () => {
        if (!editorDocumentId) {
            message.warning('编辑文档尚未初始化');
            return;
        }
        try {
            await api.saveEditorVersionManual(editorDocumentId, editorHtml, manualNote || 'manual save');
            setManualNote('');
            await loadVersions(editorDocumentId);
            message.success('已保存版本');
        } catch (e) {
            message.error('保存版本失败: ' + (e.response?.data?.detail || e.message));
        }
    }, [editorDocumentId, editorHtml, manualNote, loadVersions]);

    const handleCompareVersions = useCallback(async () => {
        if (!editorDocumentId || !diffFromId || !diffToId) return;
        try {
            const res = await api.getEditorVersionDiff(editorDocumentId, Number(diffFromId), Number(diffToId));
            setDiffContent(res.data.data?.diff || '');
        } catch (e) {
            message.error('版本对比失败: ' + (e.response?.data?.detail || e.message));
        }
    }, [editorDocumentId, diffFromId, diffToId]);

    const handleRollbackVersion = useCallback(async (versionId) => {
        if (!editorDocumentId) return;
        try {
            const res = await api.rollbackEditorVersion(editorDocumentId, versionId);
            const doc = res.data.data?.editor_document;
            if (doc?.current_html !== undefined) {
                setEditorContent(doc.current_html || '');
                syncEditorDocumentMeta(doc);
            }
            await loadVersions(editorDocumentId);
            setDiffContent('');
            message.success('已回滚到目标版本');
        } catch (e) {
            message.error('回滚失败: ' + (e.response?.data?.detail || e.message));
        }
    }, [editorDocumentId, loadVersions, setEditorContent, syncEditorDocumentMeta]);


    const handleClearEditor = useCallback(() => {
        if (editor) editor.commands.clearContent();
        setEditorHtml('');
        setDocFilename('');
        setSourceFormat('docx');
        setEditingMode('rich');
        setSourceMetadata({});
        setDiffContent('');
        handleClearGeneratedResult();
    }, [editor, handleClearGeneratedResult]);

    const latestVersion = versions[0] || null;
    const processingHistory = history.filter(item => item.status === 'processing');
    const archivedHistory = history.filter(item => item.status !== 'processing');
    const activeTask = processingHistory[0]
        || (generatedResult?.isProcessing ? {
            instruction: generatedResult.instruction,
            route: generatedResult.route,
            progress: generatedResult.progress || buildFallbackProgress('正在准备内容'),
            detail: generatedResult.progress?.message || '结果正在生成中',
            time: generatedResult.time,
            status: 'processing',
        } : null);
    const activeTaskProgress = activeTask?.progress || null;
    const activeTaskTransport = activeTask?.detail && activeTask.detail !== activeTaskProgress?.message ? activeTask.detail : '';
    const generatedResultProgress = generatedResult?.progress || (generatedResult?.isProcessing
        ? buildFallbackProgress('正在准备内容')
        : null);
    const moreActionItems = useMemo(() => ([
        { key: 'image', label: '插入图片', icon: <PictureOutlined />, disabled: !editorPolicy.inserts },
        { key: 'attachment', label: '插入附件', icon: <PaperClipOutlined />, disabled: !editorPolicy.inserts },
        { key: 'clear', label: '清空画布', icon: <ClearOutlined /> },
    ]), [editorPolicy.inserts]);

    const handleMoreAction = useCallback(({ key }) => {
        if (!editorPolicy.inserts && (key === 'image' || key === 'attachment')) return;
        if (key === 'image') imageInputRef.current?.click();
        if (key === 'attachment') attachmentInputRef.current?.click();
        if (key === 'clear') handleClearEditor();
    }, [editorPolicy.inserts, handleClearEditor]);

    const handleEditingModeChange = useCallback(async (nextMode) => {
        if (!editorDocumentId || !nextMode || nextMode === editingMode) return;
        try {
            const res = await api.updateEditorSettings(editorDocumentId, { editing_mode: nextMode });
            syncEditorDocumentMeta(res.data?.data || { editing_mode: nextMode });
            message.success(`已切换为${getEditingModeLabel(nextMode)}`);
        } catch (error) {
            message.error('切换模式失败: ' + (error.response?.data?.detail || error.message));
        }
    }, [editingMode, editorDocumentId, syncEditorDocumentMeta]);

    const handleAddPdfAnnotation = useCallback(async () => {
        const text = pdfNoteText.trim();
        const targetText = pdfHighlightTarget.trim();
        if (!editorDocumentId) return;
        const nextPage = Math.max(1, Number(pdfNotePage || 1));
        if (pdfAnnotationKind === 'highlight' && !targetText) {
            message.warning('请输入要高亮的目标文字');
            return;
        }
        if (pdfAnnotationKind !== 'highlight' && !text) {
            message.warning('请输入批注内容');
            return;
        }
        const nextAnnotations = [
            ...pdfAnnotations,
            {
                kind: pdfAnnotationKind,
                page: nextPage,
                text,
                target_text: targetText,
                color: pdfAnnotationColor,
            },
        ];
        try {
            const res = await api.updateEditorSettings(editorDocumentId, {
                source_metadata: {
                    ...sourceMetadata,
                    annotations: nextAnnotations,
                },
            });
            syncEditorDocumentMeta(res.data?.data || { source_metadata: { ...sourceMetadata, annotations: nextAnnotations } });
            setPdfNoteText('');
            setPdfHighlightTarget('');
            message.success(`已添加 PDF ${getPdfAnnotationTypeLabel(pdfAnnotationKind)}`);
        } catch (error) {
            message.error('保存 PDF 批注失败: ' + (error.response?.data?.detail || error.message));
        }
    }, [editorDocumentId, pdfAnnotationColor, pdfAnnotationKind, pdfAnnotations, pdfHighlightTarget, pdfNotePage, pdfNoteText, sourceMetadata, syncEditorDocumentMeta]);

    const handleRemovePdfAnnotation = useCallback(async (indexToRemove) => {
        if (!editorDocumentId) return;
        const nextAnnotations = pdfAnnotations.filter((_, index) => index !== indexToRemove);
        try {
            const res = await api.updateEditorSettings(editorDocumentId, {
                source_metadata: {
                    ...sourceMetadata,
                    annotations: nextAnnotations,
                },
            });
            syncEditorDocumentMeta(res.data?.data || { source_metadata: { ...sourceMetadata, annotations: nextAnnotations } });
            message.success('已移除 PDF 批注');
        } catch (error) {
            message.error('移除 PDF 批注失败: ' + (error.response?.data?.detail || error.message));
        }
    }, [editorDocumentId, pdfAnnotations, sourceMetadata, syncEditorDocumentMeta]);

    const layoutStyle = {
        '--doc-editor-sidebar-width': `${sidebarWidth}px`,
    };

    return (
        <div className="doc-editor-container">
            <input
                ref={fileInputRef}
                type="file"
                accept={DOC_EDITOR_IMPORT_ACCEPT}
                style={{ display: 'none' }}
                onChange={handleImport}
            />
            <input
                ref={imageInputRef}
                type="file"
                accept="image/*"
                multiple
                style={{ display: 'none' }}
                onChange={handleImageInsert}
            />
            <input
                ref={attachmentInputRef}
                type="file"
                multiple
                style={{ display: 'none' }}
                onChange={handleAttachmentInsert}
            />

            <div className="doc-editor-toolbar-shell">
                <div className="doc-editor-toolbar-main">
                    <Button icon={<UploadOutlined />} onClick={() => fileInputRef.current?.click()} loading={importing}>
                        {importing ? '导入中...' : '导入文件'}
                    </Button>
                    <Button icon={<DownloadOutlined />} onClick={handleExport} disabled={!editorHtml.trim()}>
                        {`导出 ${currentExportFormat.toUpperCase()}`}
                    </Button>
                    <Button icon={<SaveOutlined />} type="primary" onClick={handleManualSave} disabled={!editorDocumentId}>
                        保存版本
                    </Button>
                    <Dropdown
                        menu={{ items: moreActionItems, onClick: handleMoreAction }}
                        trigger={['click']}
                        placement="bottomRight"
                    >
                        <Button icon={<MoreOutlined />}>更多</Button>
                    </Dropdown>
                </div>
                <div className="doc-editor-toolbar-meta">
                    <div className="doc-editor-toolbar-tags">
                        {docFilename ? <Tag icon={<FileWordOutlined />} color="blue">{docFilename}</Tag> : null}
                        <Tag color="cyan">{getSourceFormatLabel(sourceFormat)}</Tag>
                        <Tag color={editingMode === 'preserve' ? 'gold' : (editingMode === 'plain' ? 'blue' : 'purple')}>
                            {getEditingModeLabel(editingMode)}
                        </Tag>
                        {editorDocumentId ? <Tag color="purple">编辑文档 #{editorDocumentId}</Tag> : null}
                    </div>
                    <span className="doc-editor-support-note">
                        中间区域只保留主编辑画布。翻译、提取等生成内容改为弹窗浏览，不会直接写回正文。
                    </span>
                </div>
            </div>

            <div className="doc-editor-layout doc-editor-workbench" style={layoutStyle}>
                <div className="doc-editor-area doc-editor-mainstage card">
                    <Spin spinning={importing} tip="正在解析文档..." size="large" wrapperClassName="doc-editor-spin-stretch">
                        <EditorToolbar editor={editor} policy={editorPolicy} />
                        <div className="doc-editor-scroll">
                            <EditorContent editor={editor} />
                        </div>
                    </Spin>
                </div>

                <div
                    className={`doc-editor-resize-handle${isSidebarResizing ? ' is-dragging' : ''}`}
                    role="separator"
                    aria-orientation="vertical"
                    aria-label="调整右侧栏宽度"
                    onPointerDown={handleSidebarResizeStart}
                />

                <aside className="doc-editor-sidebar doc-editor-sidebar-fixed">
                    <section className="doc-ops-panel card doc-editor-sidebar-card">
                        <div className="doc-editor-sidebar-scroll">
                            <div className="doc-editor-sidebar-section doc-editor-sidebar-section-hero">
                                <div className="doc-editor-panel-head">
                                    <div>
                                        <h4 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
                                            <ThunderboltOutlined style={{ color: 'var(--primary)' }} />
                                            文档操作
                                        </h4>
                                        <div className="doc-editor-support-note">
                                            常用操作集中在这里，长任务会进入下方任务面板。
                                        </div>
                                    </div>
                                </div>
                            </div>

                            {(sourceFormat === 'md' || sourceFormat === 'pdf') ? (
                                <div className="doc-editor-sidebar-section">
                                    <div className="doc-editor-section-eyebrow">操作设置</div>
                                    <div className="doc-editor-mode-panel">
                                        <div className="doc-editor-mode-head">
                                            <strong>{getSourceFormatLabel(sourceFormat)} 模式</strong>
                                            <span className="doc-editor-support-note">
                                                {sourceFormat === 'md'
                                                    ? '「原格式优先」导出时尽量保留原 Markdown 写法结构。'
                                                    : '「原格式优先」锁定正文编辑，导出原 PDF 叠加批注。'}
                                            </span>
                                        </div>
                                        <div className="doc-editor-mode-switch">
                                            <button
                                                type="button"
                                                className={`doc-editor-mode-chip${editingMode === 'preserve' ? ' is-active' : ''}`}
                                                onClick={() => handleEditingModeChange('preserve')}
                                            >
                                                原格式优先
                                            </button>
                                            <button
                                                type="button"
                                                className={`doc-editor-mode-chip${editingMode === 'free' ? ' is-active' : ''}`}
                                                onClick={() => handleEditingModeChange('free')}
                                            >
                                                自由排版
                                            </button>
                                        </div>
                                        {sourceFormat === 'pdf' && editingMode === 'free' ? (
                                            <div className="doc-editor-mode-head">
                                                <strong>自由排版导出目标</strong>
                                                <div className="doc-editor-mode-switch">
                                                    <button
                                                        type="button"
                                                        className={`doc-editor-mode-chip${(exportFormatOverride || 'docx') === 'docx' ? ' is-active' : ''}`}
                                                        onClick={() => setExportFormatOverride('docx')}
                                                    >
                                                        导出 DOCX
                                                    </button>
                                                    <button
                                                        type="button"
                                                        className={`doc-editor-mode-chip${exportFormatOverride === 'pdf' ? ' is-active' : ''}`}
                                                        onClick={() => setExportFormatOverride('pdf')}
                                                    >
                                                        导出 PDF
                                                    </button>
                                                </div>
                                            </div>
                                        ) : null}
                                    </div>
                                </div>
                            ) : null}

                            {sourceFormat === 'pdf' && editingMode === 'preserve' ? (
                                <div className="doc-editor-sidebar-section">
                                    <div className="doc-editor-section-eyebrow">PDF 批注</div>
                                    <div className="doc-editor-preserve-card">
                                        <strong>PDF 批注备注</strong>
                                        <div className="doc-editor-support-note">
                                            原格式优先模式下正文不可改写。你可以添加高亮、自由文本或批注，导出时会叠加到原 PDF。
                                        </div>
                                        <div className="doc-editor-mode-switch">
                                            <button
                                                type="button"
                                                className={`doc-editor-mode-chip${pdfAnnotationKind === 'note' ? ' is-active' : ''}`}
                                                onClick={() => setPdfAnnotationKind('note')}
                                            >
                                                批注
                                            </button>
                                            <button
                                                type="button"
                                                className={`doc-editor-mode-chip${pdfAnnotationKind === 'free_text' ? ' is-active' : ''}`}
                                                onClick={() => setPdfAnnotationKind('free_text')}
                                            >
                                                自由文本
                                            </button>
                                            <button
                                                type="button"
                                                className={`doc-editor-mode-chip${pdfAnnotationKind === 'highlight' ? ' is-active' : ''}`}
                                                onClick={() => setPdfAnnotationKind('highlight')}
                                            >
                                                高亮
                                            </button>
                                        </div>
                                        <div className="doc-editor-pdf-note-row">
                                            <Input
                                                value={pdfNotePage}
                                                onChange={e => setPdfNotePage(e.target.value.replace(/[^\d]/g, '') || '1')}
                                                placeholder="页码"
                                            />
                                            {pdfAnnotationKind === 'highlight' ? (
                                                <Input
                                                    value={pdfHighlightTarget}
                                                    onChange={e => setPdfHighlightTarget(e.target.value)}
                                                    placeholder="输入要高亮的原文片段"
                                                />
                                            ) : (
                                                <Input
                                                    value={pdfNoteText}
                                                    onChange={e => setPdfNoteText(e.target.value)}
                                                    placeholder={pdfAnnotationKind === 'free_text' ? '输入自由文本内容' : '输入批注备注内容'}
                                                />
                                            )}
                                            <Button onClick={handleAddPdfAnnotation} disabled={pdfAnnotationKind === 'highlight' ? !pdfHighlightTarget.trim() : !pdfNoteText.trim()}>
                                                添加
                                            </Button>
                                        </div>
                                        {pdfAnnotationKind === 'highlight' ? (
                                            <div className="doc-editor-pdf-note-row">
                                                <Input
                                                    value={pdfNoteText}
                                                    onChange={e => setPdfNoteText(e.target.value)}
                                                    placeholder="可选：输入高亮说明"
                                                />
                                                <Input
                                                    type="color"
                                                    value={pdfAnnotationColor}
                                                    onChange={e => setPdfAnnotationColor(e.target.value)}
                                                    placeholder="颜色"
                                                />
                                                <span className="doc-editor-support-note">高亮颜色</span>
                                            </div>
                                        ) : null}
                                        {pdfAnnotations.length ? (
                                            <div className="doc-editor-pdf-note-list">
                                                {pdfAnnotations.map((item, index) => (
                                                    <div key={`${item.page}-${index}`} className="doc-editor-pdf-note-item">
                                                        <span>第 {item.page || 1} 页 · {getPdfAnnotationTypeLabel(item.kind)}</span>
                                                        <strong>{item.target_text ? `目标：${item.target_text}` : item.text}</strong>
                                                        {item.target_text && item.text ? <small>{item.text}</small> : null}
                                                        <Button size="small" type="text" onClick={() => handleRemovePdfAnnotation(index)}>
                                                            删除
                                                        </Button>
                                                    </div>
                                                ))}
                                            </div>
                                        ) : null}
                                    </div>
                                </div>
                            ) : null}

                            <div className="doc-editor-sidebar-section">
                                <div className="doc-editor-section-eyebrow">快捷指令</div>
                                <div className="doc-editor-section-header">
                                    <strong>试试这些指令</strong>
                                    <span className="doc-editor-support-note">点一下即可带入输入框，适合快速试跑。</span>
                                </div>
                                <div className="doc-editor-example-grid">
                                    {EXAMPLE_COMMANDS.map(cmd => (
                                        <button
                                            key={cmd.label}
                                            type="button"
                                            className="doc-editor-example-command"
                                            onClick={() => setInstruction(cmd.label)}
                                            disabled={!editorPolicy.aiOps}
                                        >
                                            <span>{cmd.label}</span>
                                            <Tag color={getCapabilityTagColor(cmd.capability)} style={{ marginInlineEnd: 0 }}>
                                                {cmd.capability === 'local' ? '本地' : 'AI'}
                                            </Tag>
                                        </button>
                                    ))}
                                </div>
                            </div>

                            <div className="doc-editor-sidebar-section doc-editor-command-section">
                                <div className="doc-editor-section-eyebrow">执行入口</div>
                                <div className="doc-editor-section-header">
                                    <strong>输入操作指令</strong>
                                    <span className="doc-editor-support-note">长文本 AI 操作会自动转后台处理，并在下方记录进度。</span>
                                </div>
                                <Input.TextArea
                                    value={instruction}
                                    onChange={e => setInstruction(e.target.value)}
                                    placeholder={editorPolicy.aiOps ? '输入操作指令，例如：把标题加粗居中' : '当前模式以手工编辑为主，AI 操作已收起'}
                                    autoSize={{ minRows: 4, maxRows: 6 }}
                                    onPressEnter={e => {
                                        if (!e.shiftKey) {
                                            e.preventDefault();
                                            handleExecute();
                                        }
                                    }}
                                    disabled={executing || Boolean(activeJobId) || !editorPolicy.aiOps}
                                />
                                <Button
                                    type="primary"
                                    icon={<SendOutlined />}
                                    onClick={handleExecute}
                                    loading={executing || Boolean(activeJobId)}
                                    disabled={!instruction.trim() || !editorHtml.trim() || Boolean(activeJobId) || !editorPolicy.aiOps}
                                    block
                                    style={{ background: 'var(--primary)', borderColor: 'var(--primary)' }}
                                >
                                    {executing ? '执行中...' : (activeJobId ? '后台处理中...' : '执行操作')}
                                </Button>
                            </div>
                        </div>
                    </section>

                    <section className="doc-editor-sidepanel card doc-editor-sidebar-card">
                        {activeTask ? (
                            <div className="doc-editor-task-panel doc-editor-sidepanel-block is-highlight">
                                <div className="doc-editor-task-head">
                                    <div>
                                        <div className="doc-editor-task-title">{activeTask.instruction}</div>
                                        <div className="doc-editor-task-statusline">
                                            <span className="doc-editor-task-phase">{getDocOpPhaseLabel(activeTaskProgress)}</span>
                                            {activeTask.route ? (
                                                <Tag color={activeTask.route === 'local_format' ? 'blue' : 'gold'} style={{ marginInlineEnd: 0 }}>
                                                    {getRouteLabel(activeTask.route)}
                                                </Tag>
                                            ) : null}
                                        </div>
                                    </div>
                                    <div className="doc-editor-task-percent">{getDocOpProgressPercent(activeTaskProgress)}%</div>
                                </div>
                                <div className="doc-editor-progress-block is-task">
                                    <div className="doc-editor-progress-meta">
                                        <span>{activeTaskProgress?.message || '后台处理中'}</span>
                                        <span>{getDocOpProgressPercent(activeTaskProgress)}%</span>
                                    </div>
                                    <div className="doc-editor-progress-track">
                                        <span style={{ width: `${getDocOpProgressPercent(activeTaskProgress)}%` }} />
                                    </div>
                                    {formatDocOpProgress(activeTaskProgress) ? (
                                        <div className="doc-editor-progress-subtext">
                                            {formatDocOpProgress(activeTaskProgress)}
                                            {activeTask.time ? ` · ${activeTask.time}` : ''}
                                        </div>
                                    ) : null}
                                    {activeTaskTransport ? (
                                        <div className="doc-editor-task-transport">{activeTaskTransport}</div>
                                    ) : null}
                                </div>
                            </div>
                        ) : null}

                        <div className="doc-editor-history-panel">
                            <div className="doc-editor-panel-head compact doc-editor-sidepanel-block">
                                <div>
                                    <strong>任务 / 历史</strong>
                                    <div className="doc-editor-support-note">已完成和失败记录放在这里，生成内容改为独立弹窗浏览。</div>
                                </div>
                                <div className="doc-editor-sidepanel-actions">
                                    <Button
                                        size="small"
                                        onClick={() => setIsGeneratedResultModalOpen(true)}
                                        disabled={!generatedResult}
                                    >
                                        打开结果弹窗
                                    </Button>
                                    {generatedResult ? (
                                        <Button size="small" onClick={handleClearGeneratedResult}>
                                            清空结果
                                        </Button>
                                    ) : null}
                                </div>
                            </div>

                            <div className={`doc-editor-result-entry doc-editor-sidepanel-block${generatedResult ? '' : ' is-empty'}`}>
                                {generatedResult ? (
                                    <>
                                        <div className="doc-editor-result-entry-head">
                                            <div>
                                                <strong>{generatedResult.title || '生成结果'}</strong>
                                                <div className="doc-editor-support-note">
                                                    翻译、提取等结果已切换到弹窗查看，正文区域保持不变。
                                                </div>
                                            </div>
                                            <Button
                                                size="small"
                                                type="primary"
                                                onClick={() => setIsGeneratedResultModalOpen(true)}
                                                style={{ background: 'var(--primary)', borderColor: 'var(--primary)' }}
                                            >
                                                查看内容
                                            </Button>
                                        </div>
                                        <div className="doc-editor-generated-meta">
                                            <span>{generatedResult.instruction}</span>
                                            {generatedResult.route ? (
                                                <Tag color={generatedResult.route === 'local_format' ? 'blue' : 'gold'} style={{ marginInlineEnd: 0 }}>
                                                    {getRouteLabel(generatedResult.route) || 'AI'}
                                                </Tag>
                                            ) : null}
                                        </div>
                                        {generatedResultProgress ? (
                                            <div className="doc-editor-progress-block inline">
                                                <div className="doc-editor-progress-meta">
                                                    <span>{generatedResultProgress.message || '后台处理中'}</span>
                                                    <span>{getDocOpProgressPercent(generatedResultProgress)}%</span>
                                                </div>
                                                <div className="doc-editor-progress-track">
                                                    <span style={{ width: `${getDocOpProgressPercent(generatedResultProgress)}%` }} />
                                                </div>
                                                {formatDocOpProgress(generatedResultProgress) ? (
                                                    <div className="doc-editor-progress-subtext">
                                                        {formatDocOpProgress(generatedResultProgress)}
                                                        {generatedResult.time ? ` · ${generatedResult.time}` : ''}
                                                    </div>
                                                ) : null}
                                            </div>
                                        ) : null}
                                    </>
                                ) : (
                                    <>
                                        <strong>生成结果弹窗</strong>
                                        <div className="doc-editor-support-note">
                                            暂无生成结果。执行翻译、提取等指令后，可从这里打开独立弹窗浏览长内容。
                                        </div>
                                    </>
                                )}
                            </div>

                            <div className="doc-editor-history-section-head">
                                <strong>操作历史</strong>
                                <span className="doc-editor-support-note">{archivedHistory.length} 条记录</span>
                            </div>
                            <div className="doc-editor-history-list">
                                {archivedHistory.length === 0 ? (
                                    <div className="doc-editor-generated-empty">
                                        执行操作后，这里会显示已完成和失败记录。
                                    </div>
                                ) : (
                                    archivedHistory.map((item, i) => (
                                        <div
                                            key={`${item.time}-${i}`}
                                            className="doc-editor-history-row"
                                            style={{ borderLeftColor: item.status === 'success' ? '#52c41a' : '#ff4d4f' }}
                                        >
                                            <div className="doc-editor-history-head">
                                                <span className="doc-editor-history-title">{item.instruction}</span>
                                                <span className="doc-editor-history-time">{item.time}</span>
                                            </div>
                                            <div className="doc-editor-history-meta">
                                                <span style={{ color: item.status === 'success' ? '#52c41a' : '#ff4d4f' }}>
                                                    {item.status === 'success' ? `成功 · ${item.duration}s` : '失败'}
                                                </span>
                                                {item.route ? (
                                                    <Tag color={item.route === 'local_format' ? 'blue' : 'gold'} style={{ marginInlineEnd: 0 }}>
                                                        {getRouteLabel(item.route)}
                                                    </Tag>
                                                ) : null}
                                            </div>
                                            {item.detail ? (
                                                <div className="doc-editor-history-detail">{item.detail}</div>
                                            ) : null}
                                        </div>
                                    ))
                                )}
                            </div>
                        </div>
                    </section>

                    <div className="doc-editor-version-zone">
                        <section className={`doc-editor-version-float card doc-editor-sidebar-card${versionPanelExpanded ? ' is-expanded' : ''}`}>
                            <div className="doc-editor-float-header">
                                <div>
                                    <strong style={{ fontSize: 13 }}>版本历史</strong>
                                    <div className="doc-editor-support-note">
                                        默认折叠，只有需要回滚或对比时再展开。
                                    </div>
                                </div>
                                <div className="doc-editor-float-actions">
                                    <Button
                                        size="small"
                                        icon={<ReloadOutlined />}
                                        loading={versionsLoading}
                                        onClick={() => editorDocumentId && loadVersions(editorDocumentId)}
                                    />
                                    <Button size="small" onClick={() => setVersionPanelExpanded(prev => !prev)}>
                                        {versionPanelExpanded ? '收起' : '展开'}
                                    </Button>
                                </div>
                            </div>

                            {!versionPanelExpanded ? (
                                <div className="doc-editor-version-collapsed">
                                    {latestVersion ? (
                                        <>
                                            <Tag color="green">v{latestVersion.version_no}</Tag>
                                            <span>{latestVersion.created_at?.replace('T', ' ').slice(0, 16)}</span>
                                            <span className="doc-editor-support-note">共 {versions.length} 个版本</span>
                                        </>
                                    ) : (
                                        <span className="doc-editor-support-note">暂无版本记录</span>
                                    )}
                                </div>
                            ) : (
                                <>
                                    <Input
                                        size="small"
                                        value={manualNote}
                                        onChange={e => setManualNote(e.target.value)}
                                        placeholder="手动保存备注（可选）"
                                    />
                                    <Button size="small" block onClick={handleManualSave} disabled={!editorDocumentId}>
                                        手动保存当前版本
                                    </Button>
                                    <div className="doc-editor-version-compare">
                                        <select
                                            value={diffFromId}
                                            onChange={(e) => setDiffFromId(e.target.value)}
                                            className="doc-editor-select"
                                        >
                                            {versions.map(v => (
                                                <option key={`from-${v.id}`} value={v.id}>
                                                    v{v.version_no}
                                                </option>
                                            ))}
                                        </select>
                                        <select
                                            value={diffToId}
                                            onChange={(e) => setDiffToId(e.target.value)}
                                            className="doc-editor-select"
                                        >
                                            {versions.map(v => (
                                                <option key={`to-${v.id}`} value={v.id}>
                                                    v{v.version_no}
                                                </option>
                                            ))}
                                        </select>
                                    </div>
                                    <Button size="small" block onClick={handleCompareVersions} disabled={!diffFromId || !diffToId}>
                                        查看版本差异
                                    </Button>
                                    {diffContent && <pre className="doc-editor-diff-preview">{diffContent}</pre>}
                                    <div className="doc-editor-version-list">
                                        {versions.map(v => (
                                            <div key={v.id} className="doc-editor-version-row">
                                                <div style={{ fontSize: 12 }}>
                                                    <Tag color={v.version_no === versions[0]?.version_no ? 'green' : 'blue'}>v{v.version_no}</Tag>
                                                    <span style={{ color: 'var(--text-muted)' }}>{v.created_at?.replace('T', ' ').slice(5, 16)}</span>
                                                    {v.note ? <span style={{ marginLeft: 6, color: 'var(--text-secondary)' }}>{v.note}</span> : null}
                                                </div>
                                                <Button size="small" disabled={v.version_no === versions[0]?.version_no} onClick={() => handleRollbackVersion(v.id)}>
                                                    回滚
                                                </Button>
                                            </div>
                                        ))}
                                        {versions.length === 0 ? (
                                            <div style={{ color: 'var(--text-muted)', textAlign: 'center', padding: 12, fontSize: 12 }}>
                                                暂无版本记录
                                            </div>
                                        ) : null}
                                    </div>
                                </>
                            )}
                        </section>
                    </div>
                </aside>
            </div>

            <Modal
                open={isGeneratedResultModalOpen}
                onCancel={() => setIsGeneratedResultModalOpen(false)}
                footer={[
                    generatedResult ? (
                        <Button key="clear" onClick={handleClearGeneratedResult}>
                            清空结果
                        </Button>
                    ) : null,
                    <Button key="close" type="primary" onClick={() => setIsGeneratedResultModalOpen(false)}>
                        关闭
                    </Button>,
                ].filter(Boolean)}
                width="min(1080px, calc(100vw - 32px))"
                className="doc-editor-result-modal"
                title={generatedResult?.title || '生成结果'}
            >
                {generatedResult ? (
                    <div className="doc-editor-result-modal-body">
                        <div className="doc-editor-panel-head compact">
                            <div>
                                <strong>{generatedResult.instruction}</strong>
                                <div className="doc-editor-support-note">
                                    翻译、提取等内容在弹窗中独立浏览，不会直接写回正文。
                                </div>
                            </div>
                            {generatedResult.route ? (
                                <Tag color={generatedResult.route === 'local_format' ? 'blue' : 'gold'} style={{ marginInlineEnd: 0 }}>
                                    {getRouteLabel(generatedResult.route) || 'AI'}
                                </Tag>
                            ) : null}
                        </div>
                        {generatedResultProgress ? (
                            <div className="doc-editor-progress-block">
                                <div className="doc-editor-progress-meta">
                                    <span>{generatedResultProgress.message || '后台处理中'}</span>
                                    <span>{getDocOpProgressPercent(generatedResultProgress)}%</span>
                                </div>
                                <div className="doc-editor-progress-track">
                                    <span style={{ width: `${getDocOpProgressPercent(generatedResultProgress)}%` }} />
                                </div>
                                {formatDocOpProgress(generatedResultProgress) ? (
                                    <div className="doc-editor-progress-subtext">
                                        {formatDocOpProgress(generatedResultProgress)}
                                        {generatedResult.time ? ` · ${generatedResult.time}` : ''}
                                    </div>
                                ) : null}
                            </div>
                        ) : null}
                        <div
                            className="doc-editor-generated-body doc-editor-result-modal-content"
                            dangerouslySetInnerHTML={{ __html: generatedResult.html }}
                        />
                    </div>
                ) : (
                    <div className="doc-editor-generated-empty doc-editor-result-modal-empty">
                        暂无生成结果。执行翻译、提取等指令后，新内容会显示在这里。
                    </div>
                )}
            </Modal>
        </div>
    );
}
