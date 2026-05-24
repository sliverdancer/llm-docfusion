import React, { useState, useEffect, useRef, useCallback } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Button, Upload, message, Spin, Modal, Tag, Tooltip, Input, Select } from 'antd';
import {
    CloudUploadOutlined,
    SearchOutlined,
    FileTextOutlined,
    TableOutlined,
    RobotOutlined,
    DashboardOutlined,
    DatabaseOutlined,
    DeleteOutlined,
    DownloadOutlined,
    ThunderboltOutlined,
    SendOutlined,
    FileWordOutlined,
    FileExcelOutlined,
    FileMarkdownOutlined,
    FileOutlined,
    ReloadOutlined,
    CheckCircleOutlined,
    ClockCircleOutlined,
    ExperimentOutlined,
    ClearOutlined,
    MenuOutlined,
    PlusOutlined,
    EditOutlined,
    LeftOutlined,
    RightOutlined,
    MenuFoldOutlined,
    MenuUnfoldOutlined,
    BgColorsOutlined,
    InfoCircleOutlined,
} from '@ant-design/icons';
import * as api from './api';
import DocEditor from './DocEditor';

const THEME_STORAGE_KEY = 'docfusion-theme-preference';

function getSystemTheme() {
    if (typeof window === 'undefined' || !window.matchMedia) {
        return 'dark';
    }
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

const NAV_ITEMS = [
    { key: 'dashboard', icon: <DashboardOutlined />, label: '系统概览' },
    { key: 'gettingStarted', icon: <ExperimentOutlined />, label: '开始使用' },
    { key: 'quickFill', icon: <TableOutlined />, label: '快捷填表' },
    { key: 'advanced', icon: <FileTextOutlined />, label: '高级模式' },
    { key: 'docops', icon: <EditOutlined />, label: '文档操作' },
    { key: 'chat', icon: <RobotOutlined />, label: '智能交互' },
    { key: 'data', icon: <DatabaseOutlined />, label: '数据浏览' },
];

const APP_NAV_ITEMS = [
    { key: 'dashboard', icon: <DashboardOutlined />, label: '系统概览' },
    { key: 'gettingStarted', icon: <ExperimentOutlined />, label: '开始使用' },
    { key: 'quickFill', icon: <TableOutlined />, label: '快捷填表' },
    { key: 'advanced', icon: <FileTextOutlined />, label: '高级模式' },
    { key: 'docops', icon: <EditOutlined />, label: '文档操作' },
    { key: 'chat', icon: <RobotOutlined />, label: '智能交互' },
    { key: 'data', icon: <DatabaseOutlined />, label: '数据浏览' },
];
const APP_NAV_SECTIONS = [
    {
        key: 'primary',
        label: '主流程',
        items: ['dashboard', 'gettingStarted', 'quickFill', 'advanced'],
    },
    {
        key: 'tools',
        label: '工具页',
        items: ['docops', 'chat', 'data'],
    },
];
const FILE_ICONS = {
    doc: <FileWordOutlined />,
    docx: <FileWordOutlined />,
    xlsx: <FileExcelOutlined />,
    pdf: <FileTextOutlined />,
    png: <FileOutlined />,
    jpg: <FileOutlined />,
    jpeg: <FileOutlined />,
    bmp: <FileOutlined />,
    tiff: <FileOutlined />,
    tif: <FileOutlined />,
    webp: <FileOutlined />,
    md: <FileMarkdownOutlined />,
    txt: <FileOutlined />,
};

const STATUS_MAP = {
    uploaded: { text: '已上传', color: 'blue' },
    parsing: { text: '解析中', color: 'orange' },
    extracted: { text: '已提取', color: 'green' },
    error: { text: '错误', color: 'red' },
    completed: { text: '已完成', color: 'green' },
    pending: { text: '待处理', color: 'default' },
    filling: { text: '填写中', color: 'processing' },
    processing: { text: '进行中', color: 'processing' },
    cancelled: { text: '已取消', color: 'default' },
};

const EXTRACT_PROFILE_OPTIONS = [
    { value: 'fast', label: '快速模式（优先速度）' },
    { value: 'balanced', label: '均衡模式（推荐）' },
    { value: 'accurate', label: '精确模式（优先质量）' },
];

function formatBytes(bytes) {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
}

function normalizeFillOutputFilename(nextName, fallbackName) {
    const trimmedName = String(nextName || '').trim();
    const fallback = String(fallbackName || 'filled.xlsx').trim() || 'filled.xlsx';
    const fallbackMatch = fallback.match(/(\.[^./\\]+)$/);
    const fallbackExt = fallbackMatch ? fallbackMatch[1] : '.xlsx';

    if (!trimmedName) return '';

    const hasExtension = /(\.[^./\\]+)$/.test(trimmedName);
    return hasExtension ? trimmedName : `${trimmedName}${fallbackExt}`;
}

function getFillHistoryDateKey(record) {
    return String(record?.created_at || '').split('T')[0] || '未记录日期';
}

function getFillHistoryNameKey(record) {
    return String(record?.template_filename || record?.output_filename || '未命名结果').trim() || '未命名结果';
}

function buildFillHistoryGroups(records, groupBy) {
    const groupMap = new Map();

    records.forEach(record => {
        const key = groupBy === 'name' ? getFillHistoryNameKey(record) : getFillHistoryDateKey(record);
        const existing = groupMap.get(key) || { key, label: key, records: [] };
        existing.records.push(record);
        groupMap.set(key, existing);
    });

    const groups = Array.from(groupMap.values()).map(group => ({
        ...group,
        records: [...group.records].sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || ''))),
    }));

    if (groupBy === 'name') {
        groups.sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'));
    } else {
        groups.sort((a, b) => b.key.localeCompare(a.key));
    }

    return groups;
}

function matchesKeyword(value, keyword) {
    const normalizedKeyword = String(keyword || '').trim().toLowerCase();
    if (!normalizedKeyword) return true;
    return String(value || '').toLowerCase().includes(normalizedKeyword);
}

function renderHighlightedText(text, keyword) {
    const source = String(text ?? '');
    const query = String(keyword || '').trim();
    if (!query) return source;

    const lowerSource = source.toLowerCase();
    const lowerQuery = query.toLowerCase();
    const parts = [];
    let cursor = 0;
    let matchIndex = lowerSource.indexOf(lowerQuery);

    while (matchIndex !== -1) {
        if (matchIndex > cursor) {
            parts.push(<React.Fragment key={`text-${cursor}`}>{source.slice(cursor, matchIndex)}</React.Fragment>);
        }
        parts.push(
            <mark key={`match-${matchIndex}`} className="search-highlight">
                {source.slice(matchIndex, matchIndex + query.length)}
            </mark>
        );
        cursor = matchIndex + query.length;
        matchIndex = lowerSource.indexOf(lowerQuery, cursor);
    }

    if (cursor < source.length) {
        parts.push(<React.Fragment key={`tail-${cursor}`}>{source.slice(cursor)}</React.Fragment>);
    }

    return parts.length ? parts : source;
}

function normalizeFillHistoryRecord(record) {
    if (!record || typeof record !== 'object') return null;
    return {
        id: record.id,
        template_filename: record.template_filename || '',
        output_filename: record.output_filename || record.template_filename || '',
        response_time: record.response_time ?? 0,
        status: record.status || 'completed',
        created_at: record.created_at || new Date().toISOString(),
        source_doc_ids: Array.isArray(record.source_doc_ids) ? record.source_doc_ids : [],
        error_stage: record.error_stage || '',
        error_message: record.error_message || '',
        coverage_summary: record.coverage_summary || {},
        is_placeholder: !!record.is_placeholder,
        task_scope: record.task_scope || '',
    };
}

function buildFillErrorDetail(record) {
    const errorMessage = String(record?.error_message || '').trim();
    if (errorMessage) return errorMessage;

    const coverage = record?.coverage_summary || {};
    const blockingWarning = coverage?.blocking_warning || {};
    if (blockingWarning?.message) {
        const matchedColumns = Number(blockingWarning?.matched_columns || 0);
        const fillableColumns = Number(blockingWarning?.fillable_columns || 0);
        const missingFieldNames = Array.isArray(blockingWarning?.missing_field_names) ? blockingWarning.missing_field_names.filter(Boolean) : [];
        if (fillableColumns > 0 && matchedColumns > 0) {
            const missingHint = missingFieldNames.length ? `，缺少：${missingFieldNames.slice(0, 3).join('、')}` : '';
            return `${String(blockingWarning.message).trim()}（已匹配 ${matchedColumns}/${fillableColumns} 个字段${missingHint}）`;
        }
        return String(blockingWarning.message).trim();
    }

    const sheets = Array.isArray(coverage?.sheets) ? coverage.sheets : [];
    const weakSheets = [];
    const optionalWeakSheets = [];
    for (const sheet of sheets) {
        const summary = sheet?.coverage_summary || {};
        const fieldCount = Number(summary?.template_field_count || 0);
        const filledCount = Number(summary?.filled_field_count || 0);
        if (fieldCount <= 0) continue;
        const sheetName = String(sheet?.sheet_name || '').trim();
        const detail = sheetName ? `${sheetName} ${filledCount}/${fieldCount}` : `${filledCount}/${fieldCount}`;
        if (sheet?.required === false) {
            optionalWeakSheets.push(detail);
        } else {
            weakSheets.push(detail);
        }
    }

    if (weakSheets.length > 0) {
        return `核心区块覆盖不足：${weakSheets.slice(0, 3).join('；')}`;
    }
    if (optionalWeakSheets.length > 0) {
        return `可选区块覆盖不足：${optionalWeakSheets.slice(0, 3).join('；')}`;
    }
    return '';
}

function isRequestCanceled(error) {
    return (
        error?.code === 'ERR_CANCELED'
        || error?.name === 'CanceledError'
        || error?.message === 'canceled'
    );
}

function buildPendingDocumentRecord(file, scope = 'upload', status = 'parsing') {
    const timestamp = new Date().toISOString();
    const optimisticKey = `${scope}:${file.name}:${file.size}:${file.lastModified || 'na'}`;
    return {
        id: `temp-doc-${optimisticKey}`,
        optimistic_key: optimisticKey,
        filename: file.name,
        file_type: String(file.name.split('.').pop() || '').toLowerCase(),
        file_size: file.size || 0,
        status,
        created_at: timestamp,
        text_preview: '',
        doc_group_key: '',
        version_no: 1,
        version_count: 1,
        is_placeholder: true,
    };
}

function normalizeDocumentRecord(doc) {
    if (!doc || typeof doc !== 'object') return null;
    return {
        id: doc.id,
        optimistic_key: doc.optimistic_key || '',
        filename: doc.filename || '',
        file_type: doc.file_type || '',
        file_size: doc.file_size ?? 0,
        status: doc.status || 'uploaded',
        created_at: doc.created_at || new Date().toISOString(),
        text_preview: doc.text_preview || '',
        doc_group_key: doc.doc_group_key || '',
        version_no: doc.version_no || 1,
        version_count: doc.version_count || 1,
        is_placeholder: !!doc.is_placeholder,
    };
}

function buildPendingFillRecord(templateFile, sourceFiles = [], scope = 'quick') {
    const createdAt = new Date().toISOString();
    return {
        id: `temp-fill-${scope}-${Date.now()}`,
        template_filename: templateFile?.name || '未命名模板',
        output_filename: templateFile?.name ? `正在生成 · ${templateFile.name}` : '正在生成填写结果',
        response_time: 0,
        status: 'filling',
        created_at: createdAt,
        source_doc_ids: [],
        error_stage: '',
        error_message: '',
        coverage_summary: {
            source_file_count: sourceFiles.length || 0,
        },
        is_placeholder: true,
        task_scope: scope,
    };
}

function buildFailedFillRecord(record, errorMessage) {
    const detail = String(errorMessage || '').trim() || '填写失败，请重新检查策略和约束。';
    return {
        ...record,
        status: 'error',
        output_filename: record?.template_filename ? `填写失败 · ${record.template_filename}` : '填写失败',
        error_message: detail,
        is_placeholder: true,
    };
}

function normalizeStrategyPreview(preview) {
    if (!preview || typeof preview !== 'object') return null;
    const options = Array.isArray(preview.options) ? preview.options.filter(item => item && typeof item === 'object') : [];
    return {
        should_prompt_user: !!preview.should_prompt_user,
        recommended_option_id: preview.recommended_option_id || 'auto',
        recommended_plan_id: preview.recommended_plan_id || '',
        headline: String(preview.headline || '').trim(),
        reason: String(preview.reason || '').trim(),
        diagnostics: preview.diagnostics || {},
        constraint_active: !!preview.constraint_active,
        constraint_summary: Array.isArray(preview.constraint_summary) ? preview.constraint_summary : [],
        constraint_conflict: preview.constraint_conflict || null,
        options,
    };
}

function resolveStrategyOption(preview, selectedOptionId) {
    const options = preview?.options || [];
    if (!options.length) {
        return { id: 'auto', fill_strategy: 'auto', header_match_mode: 'expanded' };
    }
    return (
        options.find(option => option.id === selectedOptionId)
        || options.find(option => option.id === preview?.recommended_option_id)
        || options[0]
    );
}

export default function App() {
    const [activePage, setActivePage] = useState('gettingStarted');
    const [stats, setStats] = useState({ total_documents: 0, extracted_documents: 0, total_extracted_data: 0, total_table_fills: 0 });
    const [documents, setDocuments] = useState([]);
    const [dataSummary, setDataSummary] = useState([]);
    const [dataTotalCount, setDataTotalCount] = useState(0);
    const [docRecords, setDocRecords] = useState({});
    const [expandedDocs, setExpandedDocs] = useState(new Set());
    const [accuracyStats, setAccuracyStats] = useState(null);
    const [ocrStrategyStats, setOcrStrategyStats] = useState(null);
    const [operationLogs, setOperationLogs] = useState([]);
    const [fillHistory, setFillHistory] = useState([]);
    const [chatMessages, setChatMessages] = useState([]);
    const [chatInput, setChatInput] = useState('');
    const [loading, setLoading] = useState({});
    const [selectedDoc, setSelectedDoc] = useState(null);
    const [docDetail, setDocDetail] = useState(null);
    const [sidebarOpen, setSidebarOpen] = useState(false);
    const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
    const [selectedFillDocs, setSelectedFillDocs] = useState([]);
    const [tableFlowMode, setTableFlowMode] = useState('quick');
    const [advancedModeTab, setAdvancedModeTab] = useState('library');
    const [quickTemplateFile, setQuickTemplateFile] = useState(null);
    const [quickSourceFiles, setQuickSourceFiles] = useState([]);
    const [advancedTemplateFile, setAdvancedTemplateFile] = useState(null);
    const [quickConstraintExpanded, setQuickConstraintExpanded] = useState(false);
    const [advancedConstraintExpanded, setAdvancedConstraintExpanded] = useState(true);
    const [quickConstraintText, setQuickConstraintText] = useState('');
    const [advancedConstraintText, setAdvancedConstraintText] = useState('');
    const [quickConstraintFile, setQuickConstraintFile] = useState(null);
    const [advancedConstraintFile, setAdvancedConstraintFile] = useState(null);
    const [quickUseConstraints, setQuickUseConstraints] = useState(true);
    const [advancedUseConstraints, setAdvancedUseConstraints] = useState(true);
    const [quickStrategyPreview, setQuickStrategyPreview] = useState(null);
    const [advancedStrategyPreview, setAdvancedStrategyPreview] = useState(null);
    const [selectedQuickStrategyOptionId, setSelectedQuickStrategyOptionId] = useState('auto');
    const [selectedAdvancedStrategyOptionId, setSelectedAdvancedStrategyOptionId] = useState('auto');
    const [quickStrategyModalOpen, setQuickStrategyModalOpen] = useState(false);
    const [themeMode, setThemeMode] = useState(() => {
        if (typeof window === 'undefined') return 'system';
        const storedTheme = window.localStorage.getItem(THEME_STORAGE_KEY);
        return ['light', 'dark', 'system'].includes(storedTheme) ? storedTheme : 'system';
    });
    const [systemTheme, setSystemTheme] = useState(() => getSystemTheme());
    const [chatSessions, setChatSessions] = useState([]);
    const [activeSessionId, setActiveSessionId] = useState(null);
    const [editingSessionId, setEditingSessionId] = useState(null);
    const [editingTitle, setEditingTitle] = useState('');
    const [chatPanelOpen, setChatPanelOpen] = useState(true);
    const [dataSearchText, setDataSearchText] = useState('');
    const [extractionProgress, setExtractionProgress] = useState({});
    const [deleteDocTarget, setDeleteDocTarget] = useState(null);
    const [extractProfile, setExtractProfile] = useState('balanced');
    const [docVersionModalOpen, setDocVersionModalOpen] = useState(false);
    const [docVersionTarget, setDocVersionTarget] = useState(null);
    const [docVersions, setDocVersions] = useState([]);
    const [docVersionsLoading, setDocVersionsLoading] = useState(false);
    const [docDiffFromId, setDocDiffFromId] = useState(null);
    const [docDiffToId, setDocDiffToId] = useState(null);
    const [docVersionDiff, setDocVersionDiff] = useState('');
    const [renameFillTarget, setRenameFillTarget] = useState(null);
    const [renameFillValue, setRenameFillValue] = useState('');
    const [fillHistoryLoaded, setFillHistoryLoaded] = useState(false);
    const [fillHistoryGroupBy, setFillHistoryGroupBy] = useState('date');
    const [collapsedFillHistoryGroups, setCollapsedFillHistoryGroups] = useState({});
    const [fillHistorySearchText, setFillHistorySearchText] = useState('');
    const [documentSearchText, setDocumentSearchText] = useState('');
    const [fillSourceSearchText, setFillSourceSearchText] = useState('');
    const [dashboardTechExpanded, setDashboardTechExpanded] = useState(false);
    const [dashboardAnomaliesExpanded, setDashboardAnomaliesExpanded] = useState(false);
    const chatEndRef = useRef(null);
    const templateInputRef = useRef(null);
    const quickTemplateInputRef = useRef(null);
    const quickSourceInputRef = useRef(null);
    const quickConstraintInputRef = useRef(null);
    const advancedConstraintInputRef = useRef(null);
    const uploadAbortRef = useRef(null);
    const quickStrategyAbortRef = useRef(null);
    const advancedStrategyAbortRef = useRef(null);
    const quickFillAbortRef = useRef(null);
    const quickFillSubmittedRef = useRef(false);
    const advancedFillAbortRef = useRef(null);

    const setLoadingState = (key, val) => setLoading(prev => ({ ...prev, [key]: val }));
    const abortRequestRef = useCallback((ref) => {
        if (ref?.current) {
            ref.current.abort();
            ref.current = null;
        }
    }, []);
    const createAbortController = useCallback((ref) => {
        abortRequestRef(ref);
        const controller = new AbortController();
        ref.current = controller;
        return controller;
    }, [abortRequestRef]);

    const getQuickConstraintPayload = useCallback(() => {
        const hasConstraintInput = !!String(quickConstraintText || '').trim() || !!quickConstraintFile;
        if (!hasConstraintInput || !quickUseConstraints) {
            return { constraintText: '', constraintFile: null };
        }
        return {
            constraintText: String(quickConstraintText || '').trim(),
            constraintFile: quickConstraintFile,
        };
    }, [quickConstraintFile, quickConstraintText, quickUseConstraints]);

    const getAdvancedConstraintPayload = useCallback(() => {
        const hasConstraintInput = !!String(advancedConstraintText || '').trim() || !!advancedConstraintFile;
        if (!hasConstraintInput || !advancedUseConstraints) {
            return { constraintText: '', constraintFile: null };
        }
        return {
            constraintText: String(advancedConstraintText || '').trim(),
            constraintFile: advancedConstraintFile,
        };
    }, [advancedConstraintFile, advancedConstraintText, advancedUseConstraints]);

    // ==================== Data Fetching ====================

    const fetchStats = useCallback(async () => {
        try {
            const res = await api.getStats();
            setStats(res.data.data);
        } catch (e) { /* ignore */ }
    }, []);

    const fetchDocuments = useCallback(async () => {
        try {
            const res = await api.getDocuments();
            const serverDocs = (res.data.data || []).map(item => normalizeDocumentRecord(item)).filter(Boolean);
            setDocuments(prev => {
                const pendingPlaceholders = prev.filter(item => (
                    item?.is_placeholder
                    && !serverDocs.some(doc => doc.filename === item.filename && doc.file_size === item.file_size)
                ));
                return [...pendingPlaceholders, ...serverDocs].sort(
                    (a, b) => String(b.created_at || '').localeCompare(String(a.created_at || ''))
                );
            });
        } catch (e) { /* ignore */ }
    }, []);

    const fetchDataSummary = useCallback(async () => {
        try {
            const res = await api.getExtractedDataSummary();
            setDataSummary(res.data.data);
            setDataTotalCount(res.data.total || 0);
        } catch (e) { console.error('fetchDataSummary error:', e); }
    }, []);

    const fetchDocRecords = useCallback(async (docId, page = 1) => {
        setDocRecords(prev => ({ ...prev, [docId]: { ...prev[docId], loading: true } }));
        try {
            const res = await api.getAllExtractedData(page, 200, '', docId);
            setDocRecords(prev => ({
                ...prev,
                [docId]: {
                    data: res.data.data,
                    total: res.data.total,
                    page: page,
                    totalPages: res.data.total_pages,
                    loading: false
                }
            }));
        } catch (e) {
            setDocRecords(prev => ({ ...prev, [docId]: { ...prev[docId], loading: false } }));
        }
    }, []);

    const fetchFillHistory = useCallback(async (options = {}) => {
        const { silent = false, limit = 120, offset = 0 } = options;
        if (!silent) {
            setLoadingState('fillHistory', true);
        }
        try {
            const res = await api.getFillHistory(limit, offset);
            const serverHistory = (res.data.data || []).map(item => normalizeFillHistoryRecord(item)).filter(Boolean);
            setFillHistory(prev => {
                const pendingPlaceholders = prev.filter(item => item?.is_placeholder);
                return [...pendingPlaceholders, ...serverHistory].sort(
                    (a, b) => String(b.created_at || '').localeCompare(String(a.created_at || ''))
                );
            });
        } catch (e) { /* ignore */ }
        finally {
            setFillHistoryLoaded(true);
            if (!silent) {
                setLoadingState('fillHistory', false);
            }
        }
    }, []);

    const upsertFillHistoryRecord = useCallback((record) => {
        const normalizedRecord = normalizeFillHistoryRecord(record);
        if (!normalizedRecord) return;

        setFillHistory(prev => {
            const existingIndex = prev.findIndex(item => item.id === normalizedRecord.id);
            if (existingIndex === -1) {
                return [normalizedRecord, ...prev];
            }

            const next = [...prev];
            next[existingIndex] = { ...next[existingIndex], ...normalizedRecord };
            next.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
            return next;
        });
        setFillHistoryLoaded(true);
    }, []);

    const removeFillHistoryPlaceholders = useCallback((predicate) => {
        setFillHistory(prev => prev.filter(item => !(item?.is_placeholder && predicate(item))));
    }, []);

    const upsertDocumentRecords = useCallback((incomingRecords) => {
        const nextRecords = (Array.isArray(incomingRecords) ? incomingRecords : [incomingRecords])
            .map(item => normalizeDocumentRecord(item))
            .filter(Boolean);
        if (!nextRecords.length) return;

        setDocuments(prev => {
            const next = [...prev];
            nextRecords.forEach(record => {
                const existingIndex = next.findIndex(item => item.id === record.id);
                if (existingIndex === -1) {
                    next.unshift(record);
                } else {
                    next[existingIndex] = { ...next[existingIndex], ...record, is_placeholder: false };
                }
            });
            next.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
            return next;
        });
    }, []);

    const removeDocumentPlaceholders = useCallback((predicate) => {
        setDocuments(prev => prev.filter(item => !(item?.is_placeholder && predicate(item))));
    }, []);

    const clearQuickSelectionState = useCallback((options = {}) => {
        const { abortRequests = true } = options;
        if (abortRequests) {
            abortRequestRef(quickStrategyAbortRef);
            abortRequestRef(quickFillAbortRef);
        }
        setQuickTemplateFile(null);
        setQuickSourceFiles([]);
        setQuickConstraintText('');
        setQuickConstraintFile(null);
        setQuickUseConstraints(true);
        setQuickStrategyPreview(null);
        setSelectedQuickStrategyOptionId('auto');
        setQuickStrategyModalOpen(false);
        setLoadingState('quickStrategyPreview', false);
    }, [abortRequestRef]);

    const clearAdvancedSelectionState = useCallback((options = {}) => {
        const { clearDocs = false, clearTemplate = true, abortRequests = true } = options;
        if (abortRequests) {
            abortRequestRef(advancedStrategyAbortRef);
            abortRequestRef(advancedFillAbortRef);
        }
        if (clearTemplate) {
            setAdvancedTemplateFile(null);
        }
        setAdvancedConstraintText('');
        setAdvancedConstraintFile(null);
        setAdvancedUseConstraints(true);
        setAdvancedStrategyPreview(null);
        setSelectedAdvancedStrategyOptionId('auto');
        if (clearDocs) {
            setSelectedFillDocs([]);
        }
        setLoadingState('advancedStrategyPreview', false);
    }, [abortRequestRef]);

    const fetchAccuracyStats = useCallback(async () => {
        try {
            const res = await api.getAccuracyStats();
            setAccuracyStats(res.data.data);
        } catch (e) { /* ignore */ }
    }, []);

    const fetchOperationLogs = useCallback(async () => {
        try {
            const res = await api.getOperationLogs(100);
            setOperationLogs(res.data.data);
        } catch (e) { /* ignore */ }
    }, []);

    const fetchOcrStrategyStats = useCallback(async () => {
        try {
            const res = await api.getOcrStrategyStats(30, 800);
            setOcrStrategyStats(res.data.data);
        } catch (e) { /* ignore */ }
    }, []);

    const fetchChatSessions = useCallback(async ({ silent = false } = {}) => {
        try {
            const res = await api.getChatSessions();
            const sessions = Array.isArray(res.data?.data) ? res.data.data : [];
            setChatSessions(sessions);
            return sessions;
        } catch (e) {
            if (!silent) {
                message.error(`加载会话列表失败: ${e.response?.data?.detail || e.message || '请稍后重试'}`);
            }
            return [];
        }
    }, []);

    const fetchChatHistory = useCallback(async (sessionId, { silent = false } = {}) => {
        if (!sessionId) { setChatMessages([]); return; }
        try {
            const res = await api.getChatHistory(sessionId);
            const records = Array.isArray(res.data?.data) ? res.data.data : [];
            setChatMessages(records);
            return records;
        } catch (e) {
            if (!silent) {
                message.error(`加载对话历史失败: ${e.response?.data?.detail || e.message || '请稍后重试'}`);
            }
            return [];
        }
    }, []);

    const fetchQuickStrategyPreview = useCallback(async (templateFile, sourceFiles) => {
        if (!templateFile || !sourceFiles?.length) {
            abortRequestRef(quickStrategyAbortRef);
            setQuickStrategyPreview(null);
            setSelectedQuickStrategyOptionId('auto');
            return null;
        }
        const { constraintText, constraintFile } = getQuickConstraintPayload();
        const controller = createAbortController(quickStrategyAbortRef);
        setLoadingState('quickStrategyPreview', true);
        try {
            const res = await api.previewFillStrategy(
                templateFile,
                sourceFiles,
                null,
                constraintText,
                constraintFile,
                'auto',
                { signal: controller.signal },
            );
            const preview = normalizeStrategyPreview(res.data?.data);
            if (quickStrategyAbortRef.current === controller) {
                setQuickStrategyPreview(preview);
                setSelectedQuickStrategyOptionId(preview?.recommended_option_id || 'auto');
            }
            return preview;
        } catch (e) {
            if (isRequestCanceled(e)) {
                return null;
            }
            setQuickStrategyPreview(null);
            setSelectedQuickStrategyOptionId('auto');
            return null;
        } finally {
            if (quickStrategyAbortRef.current === controller) {
                quickStrategyAbortRef.current = null;
                setLoadingState('quickStrategyPreview', false);
            }
        }
    }, [abortRequestRef, createAbortController, getQuickConstraintPayload]);

    const fetchAdvancedStrategyPreview = useCallback(async (templateFile, docIds) => {
        if (!templateFile || !docIds?.length) {
            abortRequestRef(advancedStrategyAbortRef);
            setAdvancedStrategyPreview(null);
            setSelectedAdvancedStrategyOptionId('auto');
            return null;
        }
        const { constraintText, constraintFile } = getAdvancedConstraintPayload();
        const controller = createAbortController(advancedStrategyAbortRef);
        setLoadingState('advancedStrategyPreview', true);
        try {
            const res = await api.previewFillStrategy(
                templateFile,
                null,
                docIds,
                constraintText,
                constraintFile,
                'auto',
                { signal: controller.signal },
            );
            const preview = normalizeStrategyPreview(res.data?.data);
            if (advancedStrategyAbortRef.current === controller) {
                setAdvancedStrategyPreview(preview);
                setSelectedAdvancedStrategyOptionId(preview?.recommended_option_id || 'auto');
            }
            return preview;
        } catch (e) {
            if (isRequestCanceled(e)) {
                return null;
            }
            setAdvancedStrategyPreview(null);
            setSelectedAdvancedStrategyOptionId('auto');
            return null;
        } finally {
            if (advancedStrategyAbortRef.current === controller) {
                advancedStrategyAbortRef.current = null;
                setLoadingState('advancedStrategyPreview', false);
            }
        }
    }, [abortRequestRef, createAbortController, getAdvancedConstraintPayload]);

    useEffect(() => {
        fetchStats();
        fetchDocuments();
        fetchFillHistory();
    }, []);

    useEffect(() => {
        if (typeof window === 'undefined' || !window.matchMedia) return undefined;
        const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
        const handleSystemThemeChange = (event) => {
            setSystemTheme(event.matches ? 'dark' : 'light');
        };

        setSystemTheme(mediaQuery.matches ? 'dark' : 'light');
        if (typeof mediaQuery.addEventListener === 'function') {
            mediaQuery.addEventListener('change', handleSystemThemeChange);
            return () => mediaQuery.removeEventListener('change', handleSystemThemeChange);
        }

        mediaQuery.addListener(handleSystemThemeChange);
        return () => mediaQuery.removeListener(handleSystemThemeChange);
    }, []);

    useEffect(() => {
        if (typeof window !== 'undefined') {
            window.localStorage.setItem(THEME_STORAGE_KEY, themeMode);
        }

        const resolvedTheme = themeMode === 'system' ? systemTheme : themeMode;
        document.documentElement.setAttribute('data-theme', resolvedTheme);
        document.documentElement.setAttribute('data-theme-mode', themeMode);
        document.documentElement.style.colorScheme = resolvedTheme;
    }, [systemTheme, themeMode]);

    useEffect(() => {
        if (activePage === 'dashboard') {
            fetchOcrStrategyStats();
        }
        if (activePage === 'data') {
            fetchDataSummary(); fetchAccuracyStats(); fetchOperationLogs();
            setExpandedDocs(new Set()); setDocRecords({}); setDataSearchText('');
        }
        if (activePage === 'quickFill' || activePage === 'advanced') fetchFillHistory();
        if (activePage === 'chat') fetchChatSessions();
        fetchStats();
    }, [activePage]);

    // ── SSE: real-time fill status updates ───────────────────
    useEffect(() => {
        let evtSource = null;
        let retryTimer = null;
        let retryCount = 0;

        const connectSSE = () => {
            try {
                evtSource = new EventSource('/api/tables/fill-events');
                evtSource.addEventListener('connected', () => {
                    retryCount = 0; // Reset backoff on successful connection
                });
                evtSource.addEventListener('fill_status', (e) => {
                    try {
                        const data = JSON.parse(e.data);
                        if (data.id) {
                            setFillHistory(prev => prev.map(item =>
                                item.id === data.id
                                    ? { ...item, status: data.status, output_filename: data.output_filename || item.output_filename, response_time: data.response_time || item.response_time, error_message: data.error_message || item.error_message }
                                    : item
                            ));
                            if (data.status === 'completed') {
                                message.success(data.message || '填表完成');
                                fetchFillHistory({ silent: true }).catch(() => {});
                                fetchStats().catch(() => {});
                                fetchDocuments().catch(() => {});
                            } else if (data.status === 'error') {
                                message.error(data.message || '填表失败');
                            } else if (data.status === 'cancelled') {
                                message.info(data.message || '已取消');
                            }
                        }
                    } catch (_) { /* ignore parse errors */ }
                });
                evtSource.onerror = () => {
                    // Only manually reconnect if connection is permanently closed.
                    // When readyState is CONNECTING, the browser auto-reconnects.
                    if (evtSource && evtSource.readyState === EventSource.CLOSED) {
                        evtSource.close();
                        evtSource = null;
                        retryCount++;
                        const delay = Math.min(5000 * Math.pow(2, retryCount - 1), 60000);
                        retryTimer = setTimeout(connectSSE, delay);
                    }
                };
            } catch (_) {
                retryCount++;
                const delay = Math.min(5000 * Math.pow(2, retryCount - 1), 60000);
                retryTimer = setTimeout(connectSSE, delay);
            }
        };

        // Delay initial connection to let page load first
        retryTimer = setTimeout(connectSSE, 1000);

        return () => {
            if (retryTimer) clearTimeout(retryTimer);
            if (evtSource) evtSource.close();
        };
    }, []);

    const handleCancelFillTask = async (recordId) => {
        try {
            await api.cancelFillTask(recordId);
            message.success('取消请求已发送');
        } catch (e) {
            message.error(e.response?.data?.detail || '取消失败');
        }
    };

    useEffect(() => {
        if (activeSessionId) fetchChatHistory(activeSessionId);
        else setChatMessages([]);
    }, [activeSessionId]);

    useEffect(() => {
        if (!quickTemplateFile || quickSourceFiles.length === 0) {
            abortRequestRef(quickStrategyAbortRef);
            setQuickStrategyPreview(null);
            setSelectedQuickStrategyOptionId('auto');
            return;
        }
        const timer = setTimeout(() => {
            fetchQuickStrategyPreview(quickTemplateFile, quickSourceFiles);
        }, 800);
        return () => clearTimeout(timer);
    }, [abortRequestRef, fetchQuickStrategyPreview, quickTemplateFile, quickSourceFiles, quickConstraintText, quickConstraintFile]);

    useEffect(() => {
        if (!advancedTemplateFile || selectedFillDocs.length === 0) {
            abortRequestRef(advancedStrategyAbortRef);
            setAdvancedStrategyPreview(null);
            setSelectedAdvancedStrategyOptionId('auto');
            return;
        }
        const timer = setTimeout(() => {
            fetchAdvancedStrategyPreview(advancedTemplateFile, selectedFillDocs);
        }, 800);
        return () => clearTimeout(timer);
    }, [abortRequestRef, advancedTemplateFile, selectedFillDocs, fetchAdvancedStrategyPreview, advancedConstraintText, advancedConstraintFile]);

    useEffect(() => () => {
        abortRequestRef(uploadAbortRef);
        abortRequestRef(quickStrategyAbortRef);
        abortRequestRef(advancedStrategyAbortRef);
        abortRequestRef(quickFillAbortRef);
        abortRequestRef(advancedFillAbortRef);
    }, [abortRequestRef]);

    // 当有文档正在解析时，轮询进度
    useEffect(() => {
        const hasParsing = documents.some(d => d.status === 'parsing');
        if (!hasParsing) { setExtractionProgress({}); return; }

        const poll = async () => {
            try {
                const res = await api.getExtractionProgress();
                setExtractionProgress(res.data.data || {});
            } catch (e) { /* ignore */ }
            // 同时刷新文档列表以检测完成状态
            fetchDocuments();
            fetchStats();
        };
        poll();
        const timer = setInterval(poll, 3000);
        return () => clearInterval(timer);
    }, [documents.filter(d => d.status === 'parsing').length]);

    // ==================== Document Operations ====================

    const uploadTimerRef = useRef(null);
    const handleUploadDocs = (info) => {
        // Ant Design onChange fires once per file in multi-upload.
        // Use a debounce to only submit once after all files are added.
        if (uploadTimerRef.current) clearTimeout(uploadTimerRef.current);
        uploadTimerRef.current = setTimeout(async () => {
            const files = info.fileList.map(f => f.originFileObj).filter(Boolean);
            if (files.length === 0) return;

            const controller = createAbortController(uploadAbortRef);
            setLoadingState('upload', true);
            const pendingDocs = files.map(file => buildPendingDocumentRecord(file, 'upload', 'parsing'));
            upsertDocumentRecords(pendingDocs);
            try {
                const res = await api.uploadDocuments(files, extractProfile, { signal: controller.signal });
                message.success(res.data.message);
                removeDocumentPlaceholders(item => pendingDocs.some(pending => pending.optimistic_key === item.optimistic_key));
                upsertDocumentRecords(res.data?.uploaded || []);
                fetchDocuments();
                fetchStats();
            } catch (e) {
                removeDocumentPlaceholders(item => pendingDocs.some(pending => pending.optimistic_key === item.optimistic_key));
                if (!isRequestCanceled(e)) {
                    message.error('上传失败: ' + (e.response?.data?.detail || e.message));
                }
            } finally {
                if (uploadAbortRef.current === controller) {
                    uploadAbortRef.current = null;
                }
                setLoadingState('upload', false);
            }
        }, 300);
    };

    const handleExtractOne = async (docId) => {
        setLoadingState(`extract_${docId}`, true);
        try {
            const res = await api.extractDocument(docId, extractProfile);
            message.success(res.data.message);
            fetchDocuments();
            fetchStats();
        } catch (e) {
            message.error('提取失败: ' + (e.response?.data?.detail || e.message));
        } finally {
            setLoadingState(`extract_${docId}`, false);
        }
    };

    const handleExtractAll = async () => {
        setLoadingState('extractAll', true);
        try {
            const res = await api.extractAllDocuments(extractProfile);
            message.success(res.data.message);
            fetchDocuments();
            fetchStats();
        } catch (e) {
            message.error('批量提取失败: ' + (e.response?.data?.detail || e.message));
        } finally {
            setLoadingState('extractAll', false);
        }
    };

    const handleDeleteDoc = async (docId, mode = 'all') => {
        setLoadingState('deleteDoc', true);
        try {
            await api.deleteDocument(docId, mode);
            message.success(mode === 'current' ? '当前版本已删除' : '文档版本链已删除');
            fetchDocuments();
            fetchStats();
            if (docVersionTarget?.id === docId) {
                setDocVersionModalOpen(false);
                setDocVersionTarget(null);
                setDocVersions([]);
            }
        } catch (e) {
            message.error('删除失败');
        } finally {
            setLoadingState('deleteDoc', false);
        }
    };

    const loadDocVersions = useCallback(async (docId) => {
        setDocVersionsLoading(true);
        try {
            const res = await api.getDocumentVersions(docId);
            const versions = res.data.data || [];
            setDocVersions(versions);
            if (versions.length >= 2) {
                setDocDiffToId(versions[0].id);
                setDocDiffFromId(versions[1].id);
            } else if (versions.length === 1) {
                setDocDiffToId(versions[0].id);
                setDocDiffFromId(versions[0].id);
            } else {
                setDocDiffToId(null);
                setDocDiffFromId(null);
            }
        } catch (e) {
            message.error('获取版本历史失败');
        } finally {
            setDocVersionsLoading(false);
        }
    }, []);

    const handleOpenDocVersions = async (doc) => {
        setDocVersionTarget(doc);
        setDocVersionModalOpen(true);
        setDocVersionDiff('');
        setDocDiffFromId(null);
        setDocDiffToId(null);
        await loadDocVersions(doc.id);
    };

    const handleCompareDocVersions = async () => {
        if (!docVersionTarget?.id || !docDiffFromId || !docDiffToId) return;
        try {
            const res = await api.getDocumentVersionDiff(docVersionTarget.id, docDiffFromId, docDiffToId);
            setDocVersionDiff(res.data.data?.diff || '');
        } catch (e) {
            message.error('版本差异对比失败');
        }
    };

    const handleRollbackDocVersion = async (versionId) => {
        if (!docVersionTarget?.id) return;
        try {
            setLoadingState('docRollback', true);
            await api.rollbackDocumentVersion(docVersionTarget.id, versionId);
            message.success('已回滚并重新提交');
            await Promise.all([fetchDocuments(), fetchStats(), loadDocVersions(docVersionTarget.id)]);
            setDocVersionDiff('');
        } catch (e) {
            message.error('回滚失败: ' + (e.response?.data?.detail || e.message));
        } finally {
            setLoadingState('docRollback', false);
        }
    };

    const handleViewDoc = async (docId) => {
        setSelectedDoc(docId);
        try {
            const res = await api.getDocument(docId);
            setDocDetail(res.data.data);
        } catch (e) {
            message.error('获取文档详情失败');
        }
    };

    // ==================== Table Fill Operations ====================

    const handleDeleteFillRecord = async (recordId) => {
        if (!window.confirm('确定删除这条填表记录吗？')) return;
        try {
            await api.deleteFillRecord(recordId);
            message.success('记录已删除');
            fetchFillHistory();
            fetchStats();
        } catch (e) {
            message.error('删除失败');
        }
    };

    const handleOpenRenameFill = (record) => {
        setRenameFillTarget(record);
        setRenameFillValue(record?.output_filename || '');
    };

    const handleRenameFill = async () => {
        if (!renameFillTarget) return;
        const targetRecord = renameFillTarget;
        const currentFilename = targetRecord.output_filename || targetRecord.template_filename || 'filled.xlsx';
        const nextName = normalizeFillOutputFilename(renameFillValue, currentFilename);
        if (!nextName) {
            message.warning('璇疯緭鍏ユ柊鐨勬枃浠跺悕');
            return;
        }
        if (nextName === currentFilename) {
            message.info('文件名没有变化');
            setRenameFillTarget(null);
            setRenameFillValue('');
            return;
        }

        setRenameFillTarget(null);
        setRenameFillValue('');
        setFillHistory(prev => prev.map(item => (
            item.id === targetRecord.id
                ? { ...item, output_filename: nextName }
                : item
        )));

        setLoadingState('renameFill', true);
        try {
            const res = await api.renameFillRecord(targetRecord.id, nextName);
            const confirmedName = res.data?.data?.output_filename || nextName;
            setFillHistory(prev => prev.map(item => (
                item.id === targetRecord.id
                    ? { ...item, output_filename: confirmedName }
                    : item
            )));
            message.success(res.data.message || '文件名已更新');
            fetchFillHistory().catch(() => {});
        } catch (e) {
            setFillHistory(prev => prev.map(item => (
                item.id === targetRecord.id
                    ? { ...item, output_filename: currentFilename }
                    : item
            )));
            message.error('重命名失败: ' + (e.response?.data?.detail || e.message));
        } finally {
            setLoadingState('renameFill', false);
        }
    };

    const showFillDiagnostics = (result) => {
        const warnings = result?.fill_data?.warnings || [];
        const schemaWarning = warnings.find(item => item?.code === 'schema_alignment_failed');
        if (schemaWarning?.message) {
            const sheetName = schemaWarning.sheet_name ? ` [${schemaWarning.sheet_name}]` : '';
            message.warning(`${schemaWarning.message}${sheetName}`);
            return;
        }

        const verificationWarning = warnings.find(item => item?.code === 'high_risk_fields_verified');
        if (verificationWarning?.message) {
            message.info(verificationWarning.message);
        }
    };

    const submitAdvancedFill = async (templateFile, previewOverride = null) => {
        if (loading.fill) return; // prevent duplicate submissions
        const strategyOption = resolveStrategyOption(previewOverride || advancedStrategyPreview, selectedAdvancedStrategyOptionId);
        if (strategyOption?.action === 'cancel') {
            message.info('已取消本次填写');
            return;
        }
        const { constraintText, constraintFile } = getAdvancedConstraintPayload();
        const controller = createAbortController(advancedFillAbortRef);
        setLoadingState('fill', true);
        const pendingFillRecord = buildPendingFillRecord(templateFile, selectedFillDocs, 'advanced');
        upsertFillHistoryRecord(pendingFillRecord);
        try {
            const docIds = selectedFillDocs.length > 0 ? selectedFillDocs : null;
            const res = await api.uploadAndFillTable(
                templateFile,
                docIds,
                strategyOption.fill_strategy || 'auto',
                strategyOption.header_match_mode || 'expanded',
                constraintText,
                constraintFile,
                strategyOption.merge_policy || 'auto',
                strategyOption.execution_plan || null,
                { signal: controller.signal },
            );
            removeFillHistoryPlaceholders(item => item.id === pendingFillRecord.id);
            upsertFillHistoryRecord(res.data?.data);
            clearAdvancedSelectionState({ abortRequests: false });
            message.success(res.data.message);
            showFillDiagnostics(res.data.data);
            fetchFillHistory({ silent: true }).catch(() => {});
            fetchStats().catch(() => {});
            fetchDocuments().catch(() => {});
        } catch (e) {
            if (!isRequestCanceled(e)) {
                const errorDetail = e.response?.data?.detail || e.message;
                upsertFillHistoryRecord(buildFailedFillRecord(pendingFillRecord, errorDetail));
                message.error('填表失败: ' + errorDetail);
            }
        } finally {
            if (advancedFillAbortRef.current === controller) {
                advancedFillAbortRef.current = null;
            }
            setLoadingState('fill', false);
        }
    };

    const handleSelectAdvancedTemplate = async (e) => {
        const file = e?.target?.files?.[0];
        if (!file) return;
        if (templateInputRef.current) templateInputRef.current.value = '';
        setAdvancedTemplateFile(file);
    };

    const handleFillTemplate = handleSelectAdvancedTemplate;

    const handleSelectQuickTemplate = (e) => {
        const file = e?.target?.files?.[0] || null;
        setQuickTemplateFile(file);
        setQuickStrategyPreview(null);
        setSelectedQuickStrategyOptionId('auto');
        if (quickTemplateInputRef.current) quickTemplateInputRef.current.value = '';
    };

    const handleSelectQuickConstraintFile = (e) => {
        const file = e?.target?.files?.[0] || null;
        setQuickConstraintFile(file);
        setQuickUseConstraints(true);
        if (file) {
            setQuickConstraintExpanded(true);
        }
        if (quickConstraintInputRef.current) quickConstraintInputRef.current.value = '';
    };

    const handleSelectAdvancedConstraintFile = (e) => {
        const file = e?.target?.files?.[0] || null;
        setAdvancedConstraintFile(file);
        setAdvancedUseConstraints(true);
        if (file) {
            setAdvancedConstraintExpanded(true);
        }
        if (advancedConstraintInputRef.current) advancedConstraintInputRef.current.value = '';
    };

    const handleSelectQuickSourceFiles = (e) => {
        const incoming = Array.from(e?.target?.files || []);
        if (!incoming.length) return;
        setQuickSourceFiles(prev => {
            const existingKeys = new Set(prev.map(f => `${f.name}::${f.size}`));
            const deduped = incoming.filter(f => !existingKeys.has(`${f.name}::${f.size}`));
            return [...prev, ...deduped];
        });
        setQuickStrategyPreview(null);
        setSelectedQuickStrategyOptionId('auto');
        if (quickSourceInputRef.current) quickSourceInputRef.current.value = '';
    };

    const handleRemoveQuickSourceFile = (fileToRemove) => {
        setQuickSourceFiles(prev => prev.filter(f => !(f.name === fileToRemove.name && f.size === fileToRemove.size)));
        setQuickStrategyPreview(null);
        setSelectedQuickStrategyOptionId('auto');
    };

    const submitQuickFill = async (previewOverride = null, constraintOverride = null) => {
        if (loading.quickFill || quickFillSubmittedRef.current) return; // prevent duplicate submissions
        quickFillSubmittedRef.current = true;
        const strategyOption = resolveStrategyOption(previewOverride || quickStrategyPreview, selectedQuickStrategyOptionId);
        if (strategyOption?.action === 'cancel') {
            message.info('已取消本次填写');
            quickFillSubmittedRef.current = false;
            return;
        }
        const { constraintText, constraintFile } = constraintOverride || getQuickConstraintPayload();
        setQuickStrategyModalOpen(false);
        setLoadingState('quickFill', true);
        try {
            const res = await api.uploadDocumentsAndFill(
                quickTemplateFile,
                quickSourceFiles,
                extractProfile,
                strategyOption.fill_strategy || 'auto',
                strategyOption.header_match_mode || 'expanded',
                constraintText,
                constraintFile,
                strategyOption.merge_policy || 'auto',
                strategyOption.execution_plan || null,
            );
            // Backend now returns immediately with {status: 'processing', id: xxx}
            const taskData = res.data?.data;
            if (taskData) {
                // Add a pending record to the fill history
                const pendingRecord = {
                    id: taskData.id,
                    template_filename: taskData.template_filename || quickTemplateFile?.name || '',
                    output_filename: '',
                    status: 'processing',
                    response_time: 0,
                    source_doc_ids: [],
                    error_stage: '',
                    error_message: '',
                    coverage_summary: {},
                    created_at: new Date().toISOString(),
                };
                upsertFillHistoryRecord(pendingRecord);
            }
            clearQuickSelectionState({ abortRequests: false });
            message.success(res.data?.message || '任务已开始处理');
            fetchFillHistory({ silent: true }).catch(() => {});
        } catch (e) {
            if (!isRequestCanceled(e)) {
                const errorDetail = e.response?.data?.detail || e.message;
                message.error('快捷填表失败: ' + errorDetail);
            }
        } finally {
            setLoadingState('quickFill', false);
            // Delay resetting the ref to prevent rapid re-clicks from slipping
            // through during React's state batching cycle.
            setTimeout(() => { quickFillSubmittedRef.current = false; }, 800);
        }
    };

    const handleQuickFill = async () => {
        // Entry-level guard: block if already submitting or loading
        if (loading.quickFill || quickFillSubmittedRef.current) return;
        if (quickSourceFiles.length === 0) {
            message.warning('请先选择源文档');
            return;
        }
        if (!quickTemplateFile) {
            message.warning('请先选择模板文件');
            return;
        }

        let preview = quickStrategyPreview;
        if (!preview) {
            preview = await fetchQuickStrategyPreview(quickTemplateFile, quickSourceFiles);
        }
        if (preview?.should_prompt_user) {
            setQuickStrategyModalOpen(true);
            return;
        }
        await submitQuickFill(preview);
    };

    // ==================== Chat Operations ====================

    const handleSendChat = async () => {
        const msg = chatInput.trim();
        if (!msg) return;

        setChatMessages(prev => [...prev, { role: 'user', content: msg }]);
        setChatInput('');
        setLoadingState('chat', true);

        try {
            const res = await api.sendChatMessage(msg, activeSessionId);
            setChatMessages(prev => [...prev, res.data.data]);
            const returnedId = res.data.data.session_id;
            if (returnedId && returnedId !== activeSessionId) {
                setActiveSessionId(returnedId);
            }
            fetchChatSessions({ silent: true });
        } catch (e) {
            const errText = e.response?.data?.data?.content
                || e.response?.data?.detail
                || (e.code === 'ECONNABORTED' ? 'AI 回复超时，请稍后重试' : null)
                || e.message
                || '发送失败';
            setChatMessages(prev => [...prev, { role: 'assistant', content: `⚠️ ${errText}` }]);
        } finally {
            setLoadingState('chat', false);
        }
    };

    const handleClearChat = async () => {
        if (!activeSessionId) return;
        try {
            await api.clearChatHistory(activeSessionId);
            setChatMessages([]);
            fetchChatSessions({ silent: true });
            message.success('对话已清空');
        } catch (e) {
            message.error(`清空对话失败: ${e.response?.data?.detail || e.message || '请稍后重试'}`);
        }
    };

    const handleNewSession = async () => {
        setLoadingState('chatSessionCreate', true);
        try {
            const res = await api.createChatSession();
            const createdSession = res.data?.data;
            setEditingSessionId(null);
            setEditingTitle('');
            setChatMessages([]);
            setActiveSessionId(createdSession?.id ?? null);
            await fetchChatSessions({ silent: true });
        } catch (e) {
            message.error(`新建会话失败: ${e.response?.data?.detail || e.message || '请稍后重试'}`);
        } finally {
            setLoadingState('chatSessionCreate', false);
        }
    };

    const handleDeleteSession = async (sessionId) => {
        try {
            await api.deleteChatSession(sessionId);
            const remainingSessions = await fetchChatSessions({ silent: true });
            if (activeSessionId === sessionId) {
                const nextActiveId = remainingSessions[0]?.id ?? null;
                setActiveSessionId(nextActiveId);
                if (!nextActiveId) {
                    setChatMessages([]);
                }
            }
            message.success('会话已删除');
        } catch (e) {
            message.error(`删除会话失败: ${e.response?.data?.detail || e.message || '请稍后重试'}`);
        }
    };

    const handleRenameSession = async (sessionId, currentTitle) => {
        const nextTitle = editingTitle.trim();
        if (!nextTitle) {
            setEditingSessionId(null);
            setEditingTitle(currentTitle);
            message.warning('会话标题不能为空');
            return;
        }
        try {
            await api.renameChatSession(sessionId, nextTitle);
            setEditingSessionId(null);
            setEditingTitle('');
            fetchChatSessions({ silent: true });
        } catch (e) {
            message.error(`重命名失败: ${e.response?.data?.detail || e.message || '请稍后重试'}`);
        }
    };

    useEffect(() => {
        chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }, [chatMessages]);

    // ==================== Render Functions ====================

    const renderDashboard = () => renderDashboardOverview();

    const renderDocuments = () => {
        const filteredDocuments = documents.filter(doc => (
            matchesKeyword(doc.filename, documentSearchText)
            || matchesKeyword(doc.file_type, documentSearchText)
            || matchesKeyword(doc.created_at?.split('T')[0], documentSearchText)
        ));

        return (
        <>
            <div className="section-header">
                <h3><CloudUploadOutlined /> 上传文档</h3>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                    <Select
                        value={extractProfile}
                        onChange={setExtractProfile}
                        style={{ width: 170 }}
                        className="profile-select"
                        options={EXTRACT_PROFILE_OPTIONS}
                    />
                    <Button className="btn-primary" icon={<ThunderboltOutlined />} loading={loading.extractAll} onClick={handleExtractAll}>
                        一键提取全部
                    </Button>
                </div>
            </div>

            <Upload.Dragger
                multiple
                accept=".doc,.docx,.xlsx,.md,.txt,.pdf,.png,.jpg,.jpeg,.bmp,.tiff,.tif,.webp"
                showUploadList={false}
                beforeUpload={() => false}
                onChange={handleUploadDocs}
                disabled={loading.upload}
                className="upload-zone-wrapper"
            >
                <div className="upload-zone">
                    <div className="upload-icon"><CloudUploadOutlined /></div>
                    <h3>{loading.upload ? '上传中...' : '拖拽文件到这里，或点击选择文件'}</h3>
                    <p>支持 .doc / .docx / .xlsx / .md / .txt / .pdf / 图片格式，支持批量上传</p>
                </div>
            </Upload.Dragger>

            <div className="doc-list">
                <div className="section-header" style={{ marginTop: 24 }}>
                    <h3><FileTextOutlined /> 文档列表 ({filteredDocuments.length}/{documents.length})</h3>
                    <div className="history-toolbar">
                        <Input
                            allowClear
                            value={documentSearchText}
                            onChange={(e) => setDocumentSearchText(e.target.value)}
                            prefix={<SearchOutlined />}
                            placeholder="搜索文档名、类型或日期"
                            className="history-search-input"
                        />
                        <Button className="btn-secondary" icon={<ReloadOutlined />} onClick={fetchDocuments}>刷新</Button>
                    </div>
                </div>

                {documents.length === 0 ? (
                    <div className="empty-state">
                        <div className="empty-icon">📄</div>
                        <h3>暂无文档</h3>
                        <p>请先上传文档文件</p>
                    </div>
                ) : filteredDocuments.length === 0 ? (
                    <div className="empty-state">
                        <div className="empty-icon">🔎</div>
                        <h3>没有找到匹配文档</h3>
                        <p>试试更换文档名、类型或日期关键词。</p>
                    </div>
                ) : (
                    filteredDocuments.map(doc => (
                        <div className="doc-item" key={doc.id}>
                            <div className="doc-info">
                                <div className={`doc-type-icon ${doc.file_type}`}>
                                    {FILE_ICONS[doc.file_type] || <FileOutlined />}
                                </div>
                                <div>
                                    <div
                                        className="doc-name"
                                        style={{ cursor: doc.is_placeholder ? 'default' : 'pointer' }}
                                        onClick={() => {
                                            if (!doc.is_placeholder) {
                                                handleViewDoc(doc.id);
                                            }
                                        }}
                                    >
                                        {renderHighlightedText(doc.filename, documentSearchText)}
                                    </div>
                                    <div className="doc-meta">
                                        {formatBytes(doc.file_size)} · {renderHighlightedText((doc.file_type || '').toUpperCase(), documentSearchText)} · {renderHighlightedText(doc.created_at?.split('T')[0] || '', documentSearchText)}
                                        <Tag style={{ marginLeft: 8 }} color={STATUS_MAP[doc.status]?.color}>
                                            {STATUS_MAP[doc.status]?.text}
                                        </Tag>
                                        <Tag style={{ marginLeft: 8 }} color="geekblue">
                                            v{doc.version_no || 1}/{doc.version_count || 1}
                                        </Tag>
                                        {doc.status === 'parsing' && extractionProgress[String(doc.id)] && (
                                            <span className="extraction-progress-inline">
                                                <span className="progress-bar-mini">
                                                    <span className="progress-bar-fill" style={{ width: `${Math.round((extractionProgress[String(doc.id)].current / extractionProgress[String(doc.id)].total) * 100)}%` }} />
                                                </span>
                                                <span className="progress-text">
                                                    {extractionProgress[String(doc.id)].current}/{extractionProgress[String(doc.id)].total} 段 ({Math.round((extractionProgress[String(doc.id)].current / extractionProgress[String(doc.id)].total) * 100)}%)
                                                </span>
                                            </span>
                                        )}
                                    </div>
                                </div>
                            </div>
                            <div className="doc-actions">
                                {!doc.is_placeholder && doc.status !== 'extracted' && (
                                    <Tooltip title="提取信息">
                                        <Button
                                            className="btn-secondary"
                                            icon={<ExperimentOutlined />}
                                            loading={loading[`extract_${doc.id}`]}
                                            onClick={() => handleExtractOne(doc.id)}
                                            size="small"
                                        >提取</Button>
                                    </Tooltip>
                                )}
                                {!doc.is_placeholder && (
                                    <>
                                        <Tooltip title="版本管理">
                                            <Button
                                                className="btn-secondary"
                                                icon={<ClockCircleOutlined />}
                                                size="small"
                                                onClick={() => handleOpenDocVersions(doc)}
                                            >
                                                版本
                                            </Button>
                                        </Tooltip>
                                        <Button className="btn-danger" icon={<DeleteOutlined />} size="small" onClick={() => setDeleteDocTarget(doc)} />
                                    </>
                                )}
                            </div>
                        </div>
                    ))
                )}
            </div>
        </>
    );
    };

    const renderTables = () => renderQuickFillPage();

    const renderTablesV2 = () => renderQuickFillPage();

    const renderFillHistoryItem = (record) => {
        const canDownload = !!record?.id && !record?.is_placeholder && record.status === 'completed';
        const canRename = canDownload;
        const canDelete = !!record?.id && !record?.is_placeholder;
        const responseTimeLabel = record.response_time ? `${record.response_time}s` : '处理中';
        const errorDetail = buildFillErrorDetail(record);

        return (
        <div className="history-item" key={record.id}>
            <div>
                <div style={{ fontWeight: 600, fontSize: 14, marginBottom: 4 }}>
                    {renderHighlightedText(record.output_filename || record.template_filename, fillHistorySearchText)}
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 2 }}>
                    <Tag style={{ marginRight: 8 }} color={STATUS_MAP[record.status]?.color}>
                        {STATUS_MAP[record.status]?.text}
                    </Tag>
                    模板 {renderHighlightedText(record.template_filename, fillHistorySearchText)} · 耗时 {responseTimeLabel} · {renderHighlightedText(record.created_at?.split('T')[0] || '', fillHistorySearchText)}
                </div>
                {record.status === 'error' && errorDetail && (
                    <div style={{ fontSize: 12, color: 'var(--danger-color)', lineHeight: 1.5 }}>
                        {renderHighlightedText(errorDetail, fillHistorySearchText)}
                    </div>
                )}
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
                {canRename && (
                    <Button
                        className="btn-secondary"
                        icon={<EditOutlined />}
                        size="small"
                        onClick={() => handleOpenRenameFill(record)}
                    >
                        重命名
                    </Button>
                )}
                {canDownload ? (
                    <a href={api.downloadFilledTable(record.id)} target="_blank" rel="noopener noreferrer">
                        <Button className="btn-primary" icon={<DownloadOutlined />} size="small">下载</Button>
                    </a>
                ) : record.status === 'processing' ? (
                    <Button
                        className="btn-secondary"
                        size="small"
                        danger
                        onClick={() => handleCancelFillTask(record.id)}
                    >
                        取消
                    </Button>
                ) : (
                    <Button className="btn-secondary" size="small" disabled>
                        {record.status === 'error' ? '未生成文件' : record.status === 'cancelled' ? '已取消' : '生成中'}
                    </Button>
                )}
                {canDelete && (
                    <Button
                        className="btn-secondary"
                        icon={<DeleteOutlined />}
                        size="small"
                        danger
                        onClick={() => handleDeleteFillRecord(record.id)}
                    />
                )}
            </div>
        </div>
    );
    };

    const renderFillHistorySection = (title = '填表历史') => {
        const filteredHistory = fillHistory.filter(record => (
            matchesKeyword(record.output_filename, fillHistorySearchText)
            || matchesKeyword(record.template_filename, fillHistorySearchText)
            || matchesKeyword(record.created_at?.split('T')[0], fillHistorySearchText)
            || matchesKeyword(record.status, fillHistorySearchText)
        ));
        const groupedHistory = buildFillHistoryGroups(filteredHistory, fillHistoryGroupBy);
        const setAllHistoryGroupsCollapsed = (collapsed) => {
            const nextState = {};
            groupedHistory.forEach(group => {
                nextState[`${fillHistoryGroupBy}:${group.key}`] = collapsed;
            });
            setCollapsedFillHistoryGroups(prev => ({ ...prev, ...nextState }));
        };

        return (
            <div className="history-list">
                <div className="section-header history-section-header">
                    <h3><ClockCircleOutlined /> {title}</h3>
                    <div className="history-toolbar">
                        <div className="history-toolbar-search">
                            <Input
                                allowClear
                                value={fillHistorySearchText}
                                onChange={(e) => setFillHistorySearchText(e.target.value)}
                                prefix={<SearchOutlined />}
                                placeholder="搜索结果名、模板名或日期"
                                className="history-search-input"
                            />
                        </div>
                        <div className="history-toolbar-actions">
                            <Select
                                value={fillHistoryGroupBy}
                                onChange={setFillHistoryGroupBy}
                                className="history-group-select"
                                popupMatchSelectWidth={false}
                                options={[
                                    { value: 'date', label: '按日期归类' },
                                    { value: 'name', label: '按名称归类' },
                                ]}
                            />
                            <Button className="btn-secondary" onClick={() => setAllHistoryGroupsCollapsed(false)}>
                                全部展开
                            </Button>
                            <Button className="btn-secondary" onClick={() => setAllHistoryGroupsCollapsed(true)}>
                                全部收起
                            </Button>
                            <Button
                                className="btn-secondary"
                                icon={<ReloadOutlined />}
                                onClick={fetchFillHistory}
                                loading={loading.fillHistory}
                            >
                                刷新
                            </Button>
                        </div>
                    </div>
                </div>

                {!fillHistoryLoaded ? (
                    <div className="history-loading glass-card">
                        <Spin size="small" />
                        <span>正在加载填表记录...</span>
                    </div>
                ) : fillHistory.length === 0 ? (
                    <div className="empty-state">
                        <div className="empty-icon">🧾</div>
                        <h3>暂无填表记录</h3>
                        <p>上传模板并完成填表后，系统会在这里保留结果记录。</p>
                    </div>
                ) : filteredHistory.length === 0 ? (
                    <div className="empty-state">
                        <div className="empty-icon">🔎</div>
                        <h3>没有找到匹配记录</h3>
                        <p>试试搜索模板名、结果名或填写日期。</p>
                    </div>
                ) : (
                    <div className="history-groups">
                        {groupedHistory.map(group => {
                            const groupStateKey = `${fillHistoryGroupBy}:${group.key}`;
                            const isCollapsed = !!collapsedFillHistoryGroups[groupStateKey];

                            return (
                                <div className="history-group" key={groupStateKey}>
                                    <button
                                        type="button"
                                        className="history-group-header"
                                        onClick={() => setCollapsedFillHistoryGroups(prev => ({
                                            ...prev,
                                            [groupStateKey]: !isCollapsed,
                                        }))}
                                    >
                                        <div className="history-group-meta">
                                            <RightOutlined className={`history-group-chevron ${isCollapsed ? 'collapsed' : ''}`} />
                                            <span className="history-group-title">{renderHighlightedText(group.label, fillHistorySearchText)}</span>
                                            <span className="history-group-count">{group.records.length} 条</span>
                                        </div>
                                        <span className="history-group-action">{isCollapsed ? '展开' : '收起'}</span>
                                    </button>
                                    {!isCollapsed && (
                                        <div className="history-group-items">
                                            {group.records.map(renderFillHistoryItem)}
                                        </div>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                )}
            </div>
        );
    };

    const renderTaskCards = (scope, preview, reopenStrategy) => {
        const scopedTasks = fillHistory.filter(record => (
            record?.task_scope === scope
            && ['filling', 'error'].includes(String(record?.status || '').toLowerCase())
        ));
        if (!scopedTasks.length) return null;

        const visibleTasks = scopedTasks.slice(0, 3);
        return (
            <div className="task-strip">
                {visibleTasks.map(task => {
                    const errorDetail = buildFillErrorDetail(task);
                    const isError = task.status === 'error';
                    return (
                        <div key={task.id} className={`task-card ${isError ? 'is-error' : 'is-pending'}`}>
                            <div className="task-card-main">
                                <div className="task-card-title">
                                    {isError ? '填写失败' : '任务已开始处理'}
                                </div>
                                <div className="task-card-name">
                                    {task.template_filename || task.output_filename || '未命名模板'}
                                </div>
                                <div className="task-card-copy">
                                    {isError
                                        ? (errorDetail || '请重新检查策略、约束或源文件。')
                                        : '系统正在上传、提取并生成结果，新的记录已经置顶。'}
                                </div>
                            </div>
                            <div className="task-card-actions">
                                {isError ? (
                                    <>
                                        {preview && typeof reopenStrategy === 'function' ? (
                                            <Button size="small" className="btn-secondary" onClick={reopenStrategy}>
                                                重新选择策略
                                            </Button>
                                        ) : null}
                                        <Button
                                            size="small"
                                            className="btn-secondary"
                                            onClick={() => Modal.info({
                                                title: '任务详情',
                                                content: (
                                                    <div style={{ color: 'var(--text-secondary)', lineHeight: 1.7 }}>
                                                        {errorDetail || '当前没有更多详情。'}
                                                    </div>
                                                ),
                                                okText: '知道了',
                                            })}
                                        >
                                            查看详情
                                        </Button>
                                    </>
                                ) : (
                                    <Tag color="processing">进行中</Tag>
                                )}
                            </div>
                        </div>
                    );
                })}
            </div>
        );
    };

    const renderStrategyOptionCards = (preview, selectedOptionId, onSelect) => {
        const options = preview?.options || [];
        if (!options.length) return null;
        return (
            <div className="strategy-option-grid">
                {options.map(option => (
                    <button
                        key={option.id}
                        type="button"
                        className={`strategy-option-card ${selectedOptionId === option.id ? 'active' : ''}`}
                        onClick={() => onSelect(option.id)}
                    >
                        <div className="strategy-option-title">{option.label}</div>
                        <div className="strategy-option-copy">{option.description}</div>
                    </button>
                ))}
            </div>
        );
    };

    const renderStrategySummary = (preview, loadingKey) => {
        if (loading[loadingKey]) {
            return <div className="strategy-preview-hint">系统正在分析模板和文档，准备填写建议...</div>;
        }
        if (!preview) return null;
        return (
            <div className={`strategy-preview-hint ${preview.should_prompt_user ? 'is-strong' : ''}`}>
                <strong>{preview.headline || '系统建议'}</strong>
                {preview.reason ? <span>{preview.reason}</span> : null}
            </div>
        );
    };

    const renderConstraintSummary = (preview, useConstraints, onUseChange, onConfirm = null) => {
        if (!preview?.constraint_active && !preview?.constraint_summary?.length) return null;
        const rows = preview?.constraint_summary || [];
        return (
            <div className="constraint-preview-card">
                <div className="constraint-preview-header">
                    <strong>已解析约束</strong>
                    <div className="constraint-preview-actions">
                        <Button
                            size="small"
                            className={useConstraints ? 'btn-primary' : 'btn-secondary'}
                            onClick={() => { onUseChange(true); if (onConfirm) onConfirm(true); }}
                            loading={loading.quickFill}
                        >
                            确认使用这些约束
                        </Button>
                        <Button
                            size="small"
                            className={!useConstraints ? 'btn-secondary active' : 'btn-secondary'}
                            onClick={() => { onUseChange(false); if (onConfirm) onConfirm(false); }}
                            loading={loading.quickFill}
                        >
                            忽略约束继续
                        </Button>
                    </div>
                </div>
                {rows.length > 0 ? (
                    <div className="constraint-summary-list">
                        {rows.map((row, index) => (
                            <div key={`${row.label}-${index}`} className="constraint-summary-row">
                                <span className="constraint-summary-label">{row.label}</span>
                                <span className="constraint-summary-value">{row.value}</span>
                            </div>
                        ))}
                    </div>
                ) : (
                    <div className="constraint-summary-empty">系统已识别到约束，但当前没有可展示的摘要。</div>
                )}
            </div>
        );
    };

    const renderQuickFillSection = () => (
        <div className="table-flow-panel">
            {renderTaskCards('quick', quickStrategyPreview, () => setQuickStrategyModalOpen(true))}
            <div className="quick-fill-grid">
                <div className="quick-fill-card">
                    <div className="quick-fill-card-title">1. 选择源文档</div>
                    <p className="quick-fill-card-copy">支持多次添加，可上传 Word、Excel、PDF 或图片文档。</p>
                    <input
                        type="file"
                        ref={quickSourceInputRef}
                        accept=".doc,.docx,.xlsx,.md,.txt,.pdf,.png,.jpg,.jpeg,.bmp,.tiff,.tif,.webp"
                        multiple
                        style={{ display: 'none' }}
                        onChange={handleSelectQuickSourceFiles}
                    />
                    <Button className="btn-secondary" onClick={() => quickSourceInputRef.current?.click()}>
                        {quickSourceFiles.length > 0 ? '继续添加文件' : '选择源文档'}
                    </Button>
                    <div className="quick-fill-file-list">
                        {quickSourceFiles.length > 0 ? (
                            <>
                                {quickSourceFiles.map(file => (
                                    <div key={`${file.name}_${file.size}`} className="quick-fill-file-item">
                                        <span>{file.name}</span>
                                        <Button type="link" size="small" onClick={() => handleRemoveQuickSourceFile(file)}>移除</Button>
                                    </div>
                                ))}
                                <div className="quick-fill-file-count">{quickSourceFiles.length} 个文件已选择</div>
                            </>
                        ) : (
                            <div className="quick-fill-empty">还没有选择源文档</div>
                        )}
                    </div>
                </div>

                <div className="quick-fill-card">
                    <div className="quick-fill-card-title">2. 选择模板</div>
                    <p className="quick-fill-card-copy">支持 `.docx` 和 `.xlsx` 模板。</p>
                    <input
                        type="file"
                        ref={quickTemplateInputRef}
                        accept=".docx,.xlsx"
                        style={{ display: 'none' }}
                        onChange={handleSelectQuickTemplate}
                    />
                    <Button className="btn-secondary" onClick={() => quickTemplateInputRef.current?.click()}>
                        {quickTemplateFile ? '重新选择模板' : '选择模板文件'}
                    </Button>
                    <div className="quick-fill-file-list">
                        {quickTemplateFile ? (
                            <div className="quick-fill-file-item">
                                <span>{quickTemplateFile.name}</span>
                                <Button type="link" size="small" onClick={() => setQuickTemplateFile(null)}>移除</Button>
                            </div>
                        ) : (
                            <div className="quick-fill-empty">还没有选择模板文件</div>
                        )}
                    </div>
                </div>
            </div>

            <div className="constraint-panel">
                <button
                    type="button"
                    className="constraint-panel-toggle"
                    onClick={() => setQuickConstraintExpanded(prev => !prev)}
                >
                    <span>约束设置（可选）</span>
                    <span>{quickConstraintExpanded ? '收起' : '展开'}</span>
                </button>
                {quickConstraintExpanded && (
                    <div className="constraint-panel-body">
                        <Input.TextArea
                            value={quickConstraintText}
                            onChange={(e) => {
                                setQuickConstraintText(e.target.value);
                                setQuickUseConstraints(true);
                            }}
                            rows={3}
                            placeholder="可直接输入要求，例如：只保留 2020/7/1 到 2020/8/31 的国家级数据；如果两个文件都匹配国家/地区和日期，就全部填上。"
                        />
                        <div className="constraint-upload-row">
                            <input
                                type="file"
                                ref={quickConstraintInputRef}
                                accept=".txt,.docx,.pdf,.md"
                                style={{ display: 'none' }}
                                onChange={handleSelectQuickConstraintFile}
                            />
                            <Button className="btn-secondary" onClick={() => quickConstraintInputRef.current?.click()}>
                                {quickConstraintFile ? '重新选择约束文件' : '上传约束文件'}
                            </Button>
                            {quickConstraintFile ? (
                                <div className="constraint-file-chip">
                                    <span>{quickConstraintFile.name}</span>
                                    <Button
                                        type="link"
                                        size="small"
                                        onClick={() => {
                                            setQuickConstraintFile(null);
                                            setQuickUseConstraints(true);
                                        }}
                                    >
                                        移除
                                    </Button>
                                </div>
                            ) : null}
                        </div>
                    </div>
                )}
            </div>
            <div className="quick-fill-toolbar">
                <Select
                    value={extractProfile}
                    onChange={setExtractProfile}
                    style={{ width: 190 }}
                    className="profile-select"
                    options={EXTRACT_PROFILE_OPTIONS}
                />
                <Button
                    className="btn-primary"
                    icon={<ThunderboltOutlined />}
                    loading={loading.quickFill}
                    onClick={handleQuickFill}
                >
                    提取并填表
                </Button>
                {(quickTemplateFile || quickSourceFiles.length > 0) && (
                    <Button
                        icon={<ClearOutlined />}
                        onClick={() => clearQuickSelectionState()}
                    >
                        清空本次选择
                    </Button>
                )}
            </div>
            {renderStrategySummary(quickStrategyPreview, 'quickStrategyPreview')}
            {renderConstraintSummary(quickStrategyPreview, quickUseConstraints, setQuickUseConstraints)}
        </div>
    );

    const renderAdvancedFillSection = () => {
        const extractedDocs = documents.filter(d => d.status === 'extracted');
        const filteredExtractedDocs = extractedDocs.filter(doc => (
            matchesKeyword(doc.filename, fillSourceSearchText)
            || matchesKeyword(doc.created_at?.split('T')[0], fillSourceSearchText)
            || matchesKeyword(doc.file_type, fillSourceSearchText)
        ));
        return (
            <>
                {renderTaskCards('advanced', advancedStrategyPreview, null)}
                <div className="section-header">
                    <h3><TableOutlined /> 高级填表</h3>
                    <span className="inline-copy">使用已入库且已提取的文档作为数据源，再上传模板完成填表。</span>
                </div>
                <div className="doc-selector">
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                        <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-primary)' }}>选择数据源</span>
                        <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                            {selectedFillDocs.length > 0 ? `已选择 ${selectedFillDocs.length} 份文档` : '请选择至少一份已提取文档。'}
                        </span>
                    </div>
                    <Input
                        allowClear
                        value={fillSourceSearchText}
                        onChange={(e) => setFillSourceSearchText(e.target.value)}
                        prefix={<SearchOutlined />}
                        placeholder="搜索数据源文档"
                        className="history-search-input doc-selector-search"
                    />
                    {extractedDocs.length === 0 ? (
                        <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '8px 0' }}>暂无已提取的文档，请先到文档库上传并提取。</div>
                    ) : filteredExtractedDocs.length === 0 ? (
                        <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '8px 0' }}>没有找到匹配的已提取文档。</div>
                    ) : (
                        <div className="doc-selector-list">
                            {filteredExtractedDocs.map(doc => (
                                <label key={doc.id} className={`doc-selector-item ${selectedFillDocs.includes(doc.id) ? 'selected' : ''}`}>
                                    <input
                                        type="checkbox"
                                        checked={selectedFillDocs.includes(doc.id)}
                                        onChange={e => {
                                            if (e.target.checked) {
                                                setSelectedFillDocs(prev => [...prev, doc.id]);
                                            } else {
                                                setSelectedFillDocs(prev => prev.filter(id => id !== doc.id));
                                            }
                                        }}
                                    />
                                    <span className="doc-selector-content">
                                        <span className="doc-selector-name">{renderHighlightedText(doc.filename, fillSourceSearchText)}</span>
                                        <span className="doc-selector-meta">
                                            {renderHighlightedText((doc.file_type || '').toUpperCase(), fillSourceSearchText)} · {renderHighlightedText(doc.created_at?.split('T')[0] || '', fillSourceSearchText)}
                                        </span>
                                    </span>
                                    <Tag color="green" style={{ fontSize: 10, marginLeft: 'auto' }}>已提取</Tag>
                                </label>
                            ))}
                        </div>
                    )}
                    {selectedFillDocs.length > 0 && (
                        <Button size="small" type="link" onClick={() => clearAdvancedSelectionState({ clearDocs: true, clearTemplate: false })} style={{ padding: 0, fontSize: 12, marginTop: 4 }}>
                            清除选择
                        </Button>
                    )}
                </div>
                <input
                    type="file"
                    ref={templateInputRef}
                    accept=".docx,.xlsx"
                    style={{ display: 'none' }}
                    onChange={handleSelectAdvancedTemplate}
                />
                <div className="quick-fill-card advanced-template-card">
                    <div className="quick-fill-card-title">上传模板表格</div>
                    <p className="quick-fill-card-copy">选择 `.docx` 或 `.xlsx` 模板，系统会结合已选文档给出填写建议。</p>
                    <Button className="btn-secondary" onClick={() => templateInputRef.current?.click()}>
                        {advancedTemplateFile ? '重新选择模板' : '选择模板文件'}
                    </Button>
                    <div className="quick-fill-file-list">
                        {advancedTemplateFile ? (
                            <div className="quick-fill-file-item">
                                <span>{advancedTemplateFile.name}</span>
                                <Button type="link" size="small" onClick={() => clearAdvancedSelectionState()}>移除</Button>
                            </div>
                        ) : (
                            <div className="quick-fill-empty">还没有选择模板文件</div>
                        )}
                    </div>
                </div>
                <div className="constraint-panel constraint-panel-inline">
                    <button
                        type="button"
                        className="constraint-panel-toggle"
                        onClick={() => setAdvancedConstraintExpanded(prev => !prev)}
                    >
                        <span>填写约束</span>
                        <span>{advancedConstraintExpanded ? '收起' : '展开'}</span>
                    </button>
                    {advancedConstraintExpanded && (
                        <div className="constraint-panel-body">
                            <Input.TextArea
                                value={advancedConstraintText}
                                onChange={(e) => {
                                    setAdvancedConstraintText(e.target.value);
                                    setAdvancedUseConstraints(true);
                                }}
                                rows={3}
                                placeholder="可输入要求，例如：按国家/地区 + 日期保留全部匹配记录；优先结构化表，说明文档只补缺。"
                            />
                            <div className="constraint-upload-row">
                                <input
                                    type="file"
                                    ref={advancedConstraintInputRef}
                                    accept=".txt,.docx,.pdf,.md"
                                    style={{ display: 'none' }}
                                    onChange={handleSelectAdvancedConstraintFile}
                                />
                                <Button className="btn-secondary" onClick={() => advancedConstraintInputRef.current?.click()}>
                                    {advancedConstraintFile ? '重新选择约束文件' : '上传约束文件'}
                                </Button>
                                {advancedConstraintFile ? (
                                    <div className="constraint-file-chip">
                                        <span>{advancedConstraintFile.name}</span>
                                        <Button
                                            type="link"
                                            size="small"
                                            onClick={() => {
                                                setAdvancedConstraintFile(null);
                                                setAdvancedUseConstraints(true);
                                            }}
                                        >
                                            移除
                                        </Button>
                                    </div>
                                ) : null}
                            </div>
                        </div>
                    )}
                </div>
                {renderStrategySummary(advancedStrategyPreview, 'advancedStrategyPreview')}
                {renderConstraintSummary(advancedStrategyPreview, advancedUseConstraints, setAdvancedUseConstraints)}
                {advancedStrategyPreview && (
                    <div className="strategy-inline-panel">
                        <div className="strategy-inline-header">
                            <h4>填写方式</h4>
                            <span>系统会根据当前模板和文档给出建议，你也可以手动调整。</span>
                        </div>
                        {renderStrategyOptionCards(
                            advancedStrategyPreview,
                            selectedAdvancedStrategyOptionId,
                            setSelectedAdvancedStrategyOptionId,
                        )}
                    </div>
                )}
                <div className="quick-fill-toolbar advanced-fill-toolbar">
                    <Select
                        value={extractProfile}
                        onChange={setExtractProfile}
                        style={{ width: 190 }}
                        className="profile-select"
                        options={EXTRACT_PROFILE_OPTIONS}
                    />
                    <Button
                        className="btn-primary"
                        icon={<ThunderboltOutlined />}
                        loading={loading.fill}
                        onClick={() => {
                            if (!advancedTemplateFile) {
                                message.warning('请先选择模板文件');
                                return;
                            }
                            if (selectedFillDocs.length === 0) {
                                message.warning('请至少选择一份已提取文档');
                                return;
                            }
                            submitAdvancedFill(advancedTemplateFile);
                        }}
                    >
                        开始填写模板
                    </Button>
                </div>
                {renderFillHistorySection('最近填写记录')}
            </>
        );
    };
    const renderGettingStartedPage = () => (
        <>
            <div className="start-hero glass-card">
                <div className="start-hero-copy">
                    <span className="start-kicker">默认首页</span>
                    <h2>从这里开始处理文档</h2>
                    <p>上传并填表、管理文档、编辑内容或直接提问，都可以从这里开始。选择一种方式继续。</p>
                </div>
                <div className="start-hero-stats">
                    <div className="start-stat-card">
                        <strong>{stats.total_documents}</strong>
                        <span>当前文档</span>
                    </div>
                    <div className="start-stat-card">
                        <strong>{stats.extracted_documents}</strong>
                        <span>已提取文档</span>
                    </div>
                    <div className="start-stat-card">
                        <strong>{stats.total_table_fills}</strong>
                        <span>填表次数</span>
                    </div>
                </div>
            </div>
            <div className="start-mode-grid">
                <div className="action-card start-mode-card" onClick={() => setActivePage('quickFill')}>
                    <div className="action-icon">🧾</div>
                    <h3>快捷填表</h3>
                    <p>适合一次性上传模板和源文档，确认后手动发起提取并完成填写。</p>
                    <Button className="btn-primary" icon={<ThunderboltOutlined />}>开始填表</Button>
                </div>
                <div
                    className="action-card start-mode-card"
                    onClick={() => {
                        setAdvancedModeTab('library');
                        setActivePage('advanced');
                    }}
                >
                    <div className="action-icon">📚</div>
                    <h3>高级模式</h3>
                    <p>适合管理文档库、复用提取结果，或按步骤完成更复杂的填表任务。</p>
                    <Button className="btn-secondary" icon={<FileTextOutlined />}>进入高级模式</Button>
                </div>
                <div className="action-card start-mode-card" onClick={() => setActivePage('docops')}>
                    <div className="action-icon">✍️</div>
                    <h3>文档操作</h3>
                    <p>适合整理内容、修改措辞、润色段落，或继续编辑已有文档。</p>
                    <Button className="btn-secondary" icon={<EditOutlined />}>打开文档操作</Button>
                </div>
                <div className="action-card start-mode-card" onClick={() => setActivePage('chat')}>
                    <div className="action-icon">🤖</div>
                    <h3>智能交互</h3>
                    <p>适合直接提问、查看文档内容、汇总数据，或快速获取答案。</p>
                    <Button className="btn-secondary" icon={<RobotOutlined />}>开始对话</Button>
                </div>
            </div>
            <div className="start-guidance-grid">
                <div className="glass-card start-guide-card">
                    <div className="start-guide-title">推荐路径</div>
                    <div className="start-scenario-list">
                        <div><strong>想尽快得到结果</strong> 先用快捷填表。</div>
                        <div><strong>想复用已提取的数据</strong> 进入高级模式。</div>
                        <div><strong>想修改现有文档</strong> 打开文档操作。</div>
                        <div><strong>想先问再决定怎么做</strong> 进入智能交互。</div>
                    </div>
                </div>
                <div className="glass-card start-guide-card">
                    <div className="start-guide-title">开始前建议</div>
                    <div className="start-scenario-list">
                        <div>先准备好要处理的 Word、Excel、PDF 或图片文档。</div>
                        <div>模板文件建议使用 `.docx` 或 `.xlsx` 格式。</div>
                        <div>如果需要反复使用同一批文档，优先放进高级模式的文档库。</div>
                    </div>
                </div>
                <div className="glass-card start-guide-card">
                    <div className="start-guide-title">你可以这样用</div>
                    <div className="start-scenario-list">
                        <div>上传模板和源文档，直接生成可下载的填写结果。</div>
                        <div>把常用资料放进文档库，后续重复调用。</div>
                        <div>直接向系统提问，让它帮你查内容、做总结或解释数据。</div>
                    </div>
                </div>
            </div>
        </>
    );
    const renderDashboardOverviewV2 = () => {
        const dashboardOverall = ocrStrategyStats?.overall || null;
        const dashboardBusiness = ocrStrategyStats?.business_summary?.overall || null;
        const dashboardTrendSeries = ocrStrategyStats?.business_summary?.daily_trend || [];
        const dashboardTypeEffectiveness = ocrStrategyStats?.business_summary?.file_type_effectiveness || [];
        const dashboardFormula = ocrStrategyStats?.business_summary?.formula || null;
        const dashboardSlowestDocuments = ocrStrategyStats?.slowest_documents || [];
        const dashboardRecommendation = ocrStrategyStats?.layout_model_recommendation || null;
        const dashboardWindowDays = ocrStrategyStats?.window_days || 30;

        const formatRate = (value, digits = 1) => `${(((value || 0) * 100)).toFixed(digits)}%`;
        const formatSeconds = (value) => `${Number(value || 0).toFixed(2)}s`;
        const formatCompactDuration = (value) => {
            const seconds = Number(value || 0);
            if (seconds >= 60) {
                return `${(seconds / 60).toFixed(seconds >= 600 ? 0 : 1)}m`;
            }
            return `${seconds.toFixed(seconds >= 10 ? 0 : 1)}s`;
        };
        const formatSavedTime = (minutes) => {
            const value = Number(minutes || 0);
            if (value >= 60) {
                return `${(value / 60).toFixed(value >= 600 ? 0 : 1)}h`;
            }
            return `${Math.round(value)}m`;
        };

        const dashboardRecentSevenDays = dashboardTrendSeries.slice(-7).reduce((sum, item) => sum + Number(item.documents || 0), 0);
        const dashboardPeakDailyDocs = dashboardTrendSeries.reduce((max, item) => Math.max(max, Number(item.documents || 0)), 0);
        const dashboardMaxTrendDocs = Math.max(...dashboardTrendSeries.map(item => Number(item.documents || 0)), 1);
        const dashboardTrendLabelStep = dashboardTrendSeries.length > 20 ? 5 : 3;
        const dashboardSummaryHeadline = dashboardBusiness
            ? `近${dashboardWindowDays}天已处理 ${dashboardBusiness.documents} 份文档，平均 ${formatCompactDuration(dashboardBusiness.avg_total_extract_duration)} 完成，预计节省 ${formatSavedTime(dashboardBusiness.estimated_time_saved_minutes)} 人工工时。`
            : `近${dashboardWindowDays}天自动处理效果正在加载中。`;
        const dashboardSummaryCopy = dashboardBusiness
            ? `累计已入库 ${stats.total_documents} 份文档、${stats.total_extracted_data} 条结构化数据，本统计窗口用于观察整体处理规模、处理时长与工时节省效果。`
            : '系统正在汇总近期开启的 OCR、提取与处理效果统计。';

        return (
            <>
                <div className="glass-card dashboard-summary-strip">
                    <div className="dashboard-summary-main">
                        <div className="dashboard-summary-eyebrow">近 {dashboardWindowDays} 天自动处理效果</div>
                        <h2>{dashboardSummaryHeadline}</h2>
                        <p>{dashboardSummaryCopy}</p>
                    </div>
                    <div className="dashboard-summary-actions">
                        {dashboardRecommendation && (
                            <Tag color={dashboardRecommendation.should_evaluate_layout_model ? 'orange' : 'green'}>
                                {dashboardRecommendation.should_evaluate_layout_model ? '复杂版面建议评估' : '当前策略稳定'}
                            </Tag>
                        )}
                        <Button className="btn-secondary" icon={<ReloadOutlined />} onClick={fetchOcrStrategyStats}>
                            刷新
                        </Button>
                    </div>
                </div>

                {!ocrStrategyStats ? (
                    <div className="glass-card ocr-empty-panel">正在加载自动处理效果...</div>
                ) : (
                    <>
                        <div className="dashboard-value-grid">
                            <div className="glass-card dashboard-value-card">
                                <div className="dashboard-value-head">
                                    <span>处理文档数</span>
                                </div>
                                <div className="dashboard-value-icon is-violet"><FileTextOutlined /></div>
                                <div className="dashboard-value-number">{dashboardBusiness?.documents || 0}</div>
                                <div className="dashboard-value-copy">统计窗口 {dashboardWindowDays} 天</div>
                            </div>
                            <div className="glass-card dashboard-value-card">
                                <div className="dashboard-value-head">
                                    <span>平均处理时长</span>
                                </div>
                                <div className="dashboard-value-icon is-emerald"><ClockCircleOutlined /></div>
                                <div className="dashboard-value-number">{formatCompactDuration(dashboardBusiness?.avg_total_extract_duration)}</div>
                                <div className="dashboard-value-copy">单份文档平均总提取耗时</div>
                            </div>
                            <div className="glass-card dashboard-value-card">
                                <div className="dashboard-value-head">
                                    <span>预计节省工时</span>
                                    <Tooltip title={dashboardFormula?.estimated_time_saved_formula || '预计节省工时 = 处理文档数 × 人工基线时长 - 验证时间'}>
                                        <InfoCircleOutlined />
                                    </Tooltip>
                                </div>
                                <div className="dashboard-value-icon is-amber"><ThunderboltOutlined /></div>
                                <div className="dashboard-value-number">{formatSavedTime(dashboardBusiness?.estimated_time_saved_minutes)}</div>
                                <div className="dashboard-value-copy">
                                    按 {dashboardFormula?.manual_baseline_minutes_per_doc || 4} 分钟/份人工基线估算
                                </div>
                            </div>
                        </div>

                        <div className="dashboard-chart-grid">
                            <div className="glass-card dashboard-chart-card">
                                <div className="dashboard-chart-head">
                                    <div>
                                        <div className="dashboard-chart-kicker">近30天处理趋势</div>
                                        <h3>处理量趋势与吞吐稳定性</h3>
                                    </div>
                                    <div className="dashboard-chart-meta">
                                        <span>近7天 {dashboardRecentSevenDays} 份</span>
                                        <span>峰值 {dashboardPeakDailyDocs} 份/天</span>
                                        <span>平均处理 {formatCompactDuration(dashboardBusiness?.avg_total_extract_duration)}</span>
                                    </div>
                                </div>
                                {dashboardTrendSeries.length === 0 ? (
                                    <div className="ocr-type-empty">暂无趋势数据</div>
                                ) : (
                                    <div className="dashboard-trend-chart">
                                        {dashboardTrendSeries.map((item, index) => {
                                            const docs = Number(item.documents || 0);
                                            const barHeight = docs > 0 ? Math.max(10, (docs / dashboardMaxTrendDocs) * 100) : 4;
                                            return (
                                                <div
                                                    key={item.date}
                                                    className="dashboard-trend-column"
                                                    title={`${item.date} · ${docs} 份 · 平均处理 ${formatCompactDuration(item.avg_total_extract_duration)} · 平均置信度 ${formatRate(item.avg_ocr_confidence)}`}
                                                >
                                                    <div className="dashboard-trend-track">
                                                        <span style={{ height: `${barHeight}%` }} />
                                                    </div>
                                                    <div className={`dashboard-trend-label ${index % dashboardTrendLabelStep === 0 || index === dashboardTrendSeries.length - 1 ? '' : 'is-muted'}`}>
                                                        {index % dashboardTrendLabelStep === 0 || index === dashboardTrendSeries.length - 1 ? item.label : '·'}
                                                    </div>
                                                </div>
                                            );
                                        })}
                                    </div>
                                )}
                            </div>

                            <div className="glass-card dashboard-chart-card">
                                <div className="dashboard-chart-head">
                                    <div>
                                        <div className="dashboard-chart-kicker">文档类型处理表现</div>
                                        <h3>文档类型处理表现对比</h3>
                                    </div>
                                    <div className="dashboard-chart-meta">
                                        <span>平均 OCR 置信度（越高越优）</span>
                                        <span>平均处理时长（越低越优）</span>
                                    </div>
                                </div>
                                {dashboardTypeEffectiveness.length === 0 ? (
                                    <div className="ocr-type-empty">暂无类型效果数据</div>
                                ) : (
                                    <div className="dashboard-type-effect-list">
                                        {dashboardTypeEffectiveness.map(item => (
                                            <div key={item.file_type} className="dashboard-type-effect-row">
                                                <div className="dashboard-type-effect-top">
                                                    <strong>{item.label}</strong>
                                                    <span>{item.documents} 份</span>
                                                </div>
                                                <div className="dashboard-type-effect-bar">
                                                    <span style={{ width: `${Math.max(6, (item.avg_ocr_confidence || 0) * 100)}%` }} />
                                                </div>
                                                <div className="dashboard-type-effect-meta">
                                                    <span>平均置信度 {formatRate(item.avg_ocr_confidence, 0)}</span>
                                                    <span>平均处理 {formatCompactDuration(item.avg_total_extract_duration)}</span>
                                                    <span>处理量 {item.documents} 份</span>
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                )}
                            </div>
                        </div>

                        <div className="glass-card dashboard-tech-panel">
                            <button
                                type="button"
                                className="dashboard-tech-toggle"
                                onClick={() => {
                                    const next = !dashboardTechExpanded;
                                    setDashboardTechExpanded(next);
                                    if (!next) {
                                        setDashboardAnomaliesExpanded(false);
                                    }
                                }}
                            >
                                <div>
                                    <div className="dashboard-chart-kicker">可折叠技术详情</div>
                                    <div className="dashboard-tech-toggle-title">复杂版面增强与异常样本诊断</div>
                                </div>
                                <span>{dashboardTechExpanded ? '收起' : '展开'}</span>
                            </button>

                            {dashboardTechExpanded && (
                                <div className="dashboard-tech-body">
                                    <div className="dashboard-tech-grid">
                                        <div className="dashboard-tech-metric">
                                            <div className="dashboard-tech-label">复杂版面增强启动率</div>
                                            <div className="dashboard-tech-value">{formatRate(dashboardOverall?.stage2_trigger_rate)}</div>
                                            <div className="dashboard-tech-copy">复杂版面共触发 {dashboardOverall?.stage2_triggered_images || 0} 次增强识别</div>
                                        </div>
                                        <div className="dashboard-tech-metric">
                                            <div className="dashboard-tech-label">复杂版面增强采纳率</div>
                                            <div className="dashboard-tech-value">{formatRate(dashboardOverall?.stage2_use_rate)}</div>
                                            <div className="dashboard-tech-copy">最终采用增强结果 {dashboardOverall?.stage2_used_images || 0} 次</div>
                                        </div>
                                        <div className="dashboard-tech-metric">
                                            <div className="dashboard-tech-label">OCR 影像页数</div>
                                            <div className="dashboard-tech-value">{dashboardOverall?.ocr_images || 0}</div>
                                            <div className="dashboard-tech-copy">参与 OCR 策略判断的图像/页面总量</div>
                                        </div>
                                        <div className="dashboard-tech-metric">
                                            <div className="dashboard-tech-label">异常样本入口</div>
                                            <div className="dashboard-tech-value">{dashboardSlowestDocuments.length}</div>
                                            <div className="dashboard-tech-copy">默认隐藏文件名，仅在排障时查看最近高耗时样本</div>
                                            <Button
                                                className="btn-secondary"
                                                size="small"
                                                onClick={() => setDashboardAnomaliesExpanded(prev => !prev)}
                                            >
                                                {dashboardAnomaliesExpanded ? '隐藏样本' : '查看样本'}
                                            </Button>
                                        </div>
                                    </div>

                                    {dashboardRecommendation && (
                                        <div className="dashboard-tech-note">
                                            <Tag color={dashboardRecommendation.should_evaluate_layout_model ? 'orange' : 'green'}>
                                                {dashboardRecommendation.should_evaluate_layout_model ? '建议评估复杂版面模型' : '当前策略稳定'}
                                            </Tag>
                                            <span>{dashboardRecommendation.note}</span>
                                        </div>
                                    )}

                                    {dashboardAnomaliesExpanded && (
                                        <div className="dashboard-anomaly-list">
                                            {dashboardSlowestDocuments.length === 0 ? (
                                                <div className="ocr-type-empty">暂无异常样本</div>
                                            ) : dashboardSlowestDocuments.slice(0, 6).map(item => (
                                                <div key={`${item.document_id}-${item.document_name}`} className="dashboard-anomaly-item">
                                                    <div className="dashboard-anomaly-main">
                                                        <div className="dashboard-anomaly-name">{item.document_name}</div>
                                                        <div className="dashboard-anomaly-meta">
                                                            {item.file_type || 'unknown'} · {item.ocr_images} 张图片 · 增强触发 {item.stage2_triggered_images} 次
                                                        </div>
                                                    </div>
                                                    <div className="dashboard-anomaly-time">{formatSeconds(item.total_extract_duration)}</div>
                                                </div>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    </>
                )}
            </>
        );
    };

    const renderDashboardOverview = () => {
        const overall = ocrStrategyStats?.overall || null;
        const byFileType = Object.entries(ocrStrategyStats?.by_file_type || {});
        const slowestDocuments = ocrStrategyStats?.slowest_documents || [];
        const recommendation = ocrStrategyStats?.layout_model_recommendation || null;

        const formatRate = (value) => `${(((value || 0) * 100)).toFixed(1)}%`;
        const formatSeconds = (value) => `${Number(value || 0).toFixed(2)}s`;

        return (
            <>
                <div className="welcome-section">
                    <h2>DocFusion 文档智能融合系统</h2>
                    <p>这里保留系统运行概况、OCR 监控和解析趋势，流程入口已迁移到“开始使用”。</p>
                </div>

                <div className="dashboard-stats">
                    <div className="stat-card">
                        <div className="stat-icon purple"><FileTextOutlined /></div>
                        <div className="stat-number">{stats.total_documents}</div>
                        <div className="stat-title">文档总数</div>
                    </div>
                    <div className="stat-card">
                        <div className="stat-icon cyan"><CheckCircleOutlined /></div>
                        <div className="stat-number">{stats.extracted_documents}</div>
                        <div className="stat-title">已提取文档</div>
                    </div>
                    <div className="stat-card">
                        <div className="stat-icon green"><DatabaseOutlined /></div>
                        <div className="stat-number">{stats.total_extracted_data}</div>
                        <div className="stat-title">结构化数据</div>
                    </div>
                    <div className="stat-card">
                        <div className="stat-icon amber"><TableOutlined /></div>
                        <div className="stat-number">{stats.total_table_fills}</div>
                        <div className="stat-title">填表次数</div>
                    </div>
                </div>

                <div className="section-header">
                    <h3><ExperimentOutlined /> OCR 运行概况</h3>
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                        {recommendation && (
                            <Tag color={recommendation.should_evaluate_layout_model ? 'orange' : 'green'}>
                                {recommendation.should_evaluate_layout_model ? '建议评估版面模型' : '当前策略稳定'}
                            </Tag>
                        )}
                        <Button className="btn-secondary" icon={<ReloadOutlined />} onClick={fetchOcrStrategyStats}>
                            刷新
                        </Button>
                    </div>
                </div>

                {!ocrStrategyStats ? (
                    <div className="glass-card ocr-empty-panel">正在加载 OCR 统计...</div>
                ) : (
                    <>
                        <div className="ocr-metrics-grid">
                            <div className="glass-card ocr-metric-card">
                                <div className="ocr-metric-label">最近文档数</div>
                                <div className="ocr-metric-value">{overall?.documents || 0}</div>
                                <div className="ocr-metric-sub">统计窗口 {ocrStrategyStats.window_days} 天</div>
                            </div>
                            <div className="glass-card ocr-metric-card">
                                <div className="ocr-metric-label">OCR 图片数</div>
                                <div className="ocr-metric-value">{overall?.ocr_images || 0}</div>
                                <div className="ocr-metric-sub">参与策略判断的图片总量</div>
                            </div>
                            <div className="glass-card ocr-metric-card">
                                <div className="ocr-metric-label">二阶段触发率</div>
                                <div className="ocr-metric-value">{formatRate(overall?.stage2_trigger_rate)}</div>
                                <div className="ocr-metric-sub">增强触发 {overall?.stage2_triggered_images || 0} 次</div>
                            </div>
                            <div className="glass-card ocr-metric-card">
                                <div className="ocr-metric-label">二阶段接管率</div>
                                <div className="ocr-metric-value">{formatRate(overall?.stage2_use_rate)}</div>
                                <div className="ocr-metric-sub">最终采用增强结果 {overall?.stage2_used_images || 0} 次</div>
                            </div>
                            <div className="glass-card ocr-metric-card">
                                <div className="ocr-metric-label">平均解析耗时</div>
                                <div className="ocr-metric-value">{formatSeconds(overall?.avg_parse_duration)}</div>
                                <div className="ocr-metric-sub">parse 阶段平均时长</div>
                            </div>
                            <div className="glass-card ocr-metric-card">
                                <div className="ocr-metric-label">平均总提取耗时</div>
                                <div className="ocr-metric-value">{formatSeconds(overall?.avg_total_extract_duration)}</div>
                                <div className="ocr-metric-sub">extract_document 平均时长</div>
                            </div>
                        </div>

                        <div className="dashboard-overview-grid">
                            <div className="glass-card ocr-panel">
                                <div className="ocr-panel-title">按文件类型观察策略表现</div>
                                <div className="ocr-type-table">
                                    <div className="ocr-type-row ocr-type-head">
                                        <span>类型</span>
                                        <span>样本</span>
                                        <span>触发率</span>
                                        <span>接管率</span>
                                        <span>平均耗时</span>
                                    </div>
                                    {byFileType.length === 0 ? (
                                        <div className="ocr-type-empty">暂无统计样本</div>
                                    ) : byFileType.map(([fileType, data]) => (
                                        <div key={fileType} className="ocr-type-row">
                                            <span>{fileType || 'unknown'}</span>
                                            <span>{data.documents}</span>
                                            <span>{formatRate(data.stage2_trigger_rate)}</span>
                                            <span>{formatRate(data.stage2_use_rate)}</span>
                                            <span>{formatSeconds(data.avg_total_extract_duration)}</span>
                                        </div>
                                    ))}
                                </div>
                            </div>

                            <div className="glass-card ocr-panel">
                                <div className="ocr-panel-title">最近最慢文档</div>
                                {slowestDocuments.length === 0 ? (
                                    <div className="ocr-type-empty">暂无慢文档样本</div>
                                ) : (
                                    <div className="ocr-slowest-list">
                                        {slowestDocuments.slice(0, 6).map(item => (
                                            <div key={`${item.document_id}-${item.document_name}`} className="ocr-slowest-item">
                                                <div className="ocr-slowest-main">
                                                    <div className="ocr-slowest-name">{item.document_name}</div>
                                                    <div className="ocr-slowest-meta">
                                                        {item.file_type} · {item.ocr_images} 张图片 · 二阶段触发 {item.stage2_triggered_images} 次
                                                    </div>
                                                </div>
                                                <div className="ocr-slowest-time">{formatSeconds(item.total_extract_duration)}</div>
                                            </div>
                                        ))}
                                    </div>
                                )}
                            </div>
                        </div>
                    </>
                )}

                <div className="dashboard-note glass-card" style={{ display: 'none' }}>
                    <div className="dashboard-note-title">系统概览不再承载流程入口</div>
                    <p>如果要开始任务，请直接去“开始使用”选择快捷填表或高级模式。</p>
                </div>
            </>
        );
    };

    const renderQuickFillPage = () => (
        <>
            <div className="glass-card page-intro-card">
                <div className="page-intro-badge">默认推荐</div>
                <h3>一次上传模板和源文档，手动提取并填表</h3>
                <p>适合快速完成单次任务。上传完成后点击按钮即可发起提取并填表，并生成可下载的填写结果。</p>
            </div>
            {renderQuickFillSection()}
            {renderFillHistorySection('最近填表记录')}
        </>
    );
    const renderAdvancedModePage = () => (
        <>
            <div className="glass-card page-intro-card">
                <div className="page-intro-badge">进阶工作流</div>
                <h3>在一个页面里完成文档管理和高级填表</h3>
                <p>适合已经有文档库、需要复用提取结果，或希望按步骤检查和完成复杂任务的场景。</p>
            </div>
            <div className="advanced-tabs">
                <button
                    type="button"
                    className={`advanced-tab ${advancedModeTab === 'library' ? 'active' : ''}`}
                    onClick={() => setAdvancedModeTab('library')}
                >
                    文档库
                </button>
                <button
                    type="button"
                    className={`advanced-tab ${advancedModeTab === 'fill' ? 'active' : ''}`}
                    onClick={() => setAdvancedModeTab('fill')}
                >
                    高级填表
                </button>
            </div>
            <div className="advanced-panel">
                {advancedModeTab === 'library' ? renderDocuments() : renderAdvancedFillSection()}
            </div>
        </>
    );
    const handleToggleDoc = (docId) => {
        const newExpanded = new Set(expandedDocs);
        if (newExpanded.has(docId)) {
            newExpanded.delete(docId);
        } else {
            newExpanded.add(docId);
            if (!docRecords[docId]) {
                fetchDocRecords(docId, 1);
            }
        }
        setExpandedDocs(newExpanded);
    };

    const handleDataSearch = (value) => {
        setDataSearchText(value);
    };

    const renderData = () => {
        const EVENT_LABELS = {
            parse: '📄 解析', extract: '🔍 提取', llm_fallback: '🤖 LLM兜底',
            extract_complete: '✅ 完成', extract_error: '❌ 失败', upload: '📤 上传',
            table_fill: '📊 填表', ocr: '📷 OCR', doc_edit: '✏️ 编辑',
            txt_doc_type_classify: '📋 分类', fill_start: '🔧 开始填写', fill_complete: '✅ 填写完成'
        };
        const EVENT_COLORS = {
            parse: '#1890ff', extract: '#52c41a', llm_fallback: '#722ed1',
            extract_complete: '#13c2c2', extract_error: '#ff4d4f', upload: '#faad14',
            table_fill: '#eb2f96', ocr: '#fa8c16'
        };

        const filtered = dataSearchText.trim()
            ? dataSummary.filter(d =>
                d.filename.toLowerCase().includes(dataSearchText.toLowerCase())
            )
            : dataSummary;

        return (
            <>
                {/* === 准确率统计 + 操作日志 === */}
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, marginBottom: 24 }}>
                    {/* 准确率统计卡片 */}
                    <div className="card data-accuracy-card" style={{ padding: 20 }}>
                        <h4 style={{ margin: '0 0 12px', display: 'flex', alignItems: 'center', gap: 8 }}>
                            提取准确率统计
                        </h4>
                        {accuracyStats ? (
                            <>
                                <div className="data-accuracy-value" style={{ fontSize: 28, fontWeight: 700, color: 'var(--primary)', marginBottom: 8 }}>
                                    {(accuracyStats.avg_confidence * 100).toFixed(1)}%
                                    <span style={{ fontSize: 13, color: 'var(--text-muted)', fontWeight: 400, marginLeft: 8 }}>平均置信度</span>
                                </div>
                                {/* 分布条 */}
                                <div className="data-accuracy-bar" style={{ display: 'flex', gap: 4, height: 24, borderRadius: 12, overflow: 'hidden', marginBottom: 12 }}>
                                    {accuracyStats.distribution.high > 0 && (
                                        <div className="data-accuracy-segment is-high" style={{
                                            flex: accuracyStats.distribution.high,
                                            background: 'linear-gradient(135deg, #52c41a, #73d13d)',
                                            display: 'flex', alignItems: 'center', justifyContent: 'center',
                                            fontSize: 11, color: '#fff', fontWeight: 600
                                        }}>高 {accuracyStats.distribution.high}</div>
                                    )}
                                    {accuracyStats.distribution.medium > 0 && (
                                        <div className="data-accuracy-segment is-medium" style={{
                                            flex: accuracyStats.distribution.medium,
                                            background: 'linear-gradient(135deg, #faad14, #ffc53d)',
                                            display: 'flex', alignItems: 'center', justifyContent: 'center',
                                            fontSize: 11, color: '#fff', fontWeight: 600
                                        }}>中 {accuracyStats.distribution.medium}</div>
                                    )}
                                    {accuracyStats.distribution.low > 0 && (
                                        <div className="data-accuracy-segment is-low" style={{
                                            flex: accuracyStats.distribution.low,
                                            background: 'linear-gradient(135deg, #ff4d4f, #ff7875)',
                                            display: 'flex', alignItems: 'center', justifyContent: 'center',
                                            fontSize: 11, color: '#fff', fontWeight: 600
                                        }}>低 {accuracyStats.distribution.low}</div>
                                    )}
                                </div>
                                <div className="data-accuracy-summary" style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                                    高置信（&gt;=90%）: {accuracyStats.distribution.high} ·
                                    中置信（60-89%）: {accuracyStats.distribution.medium} ·
                                    低置信（&lt;60%）: {accuracyStats.distribution.low}
                                </div>
                            </>
                        ) : (
                            <div style={{ color: 'var(--text-muted)', textAlign: 'center', padding: 20 }}>加载中...</div>
                        )}
                    </div>

                    {/* 操作日志卡片 */}
                    <div className="card data-log-card" style={{ padding: 20, maxHeight: 280, overflow: 'auto' }}>
                        <h4 className="data-panel-title" style={{ margin: '0 0 12px', display: 'flex', alignItems: 'center', gap: 8 }}>
                            操作日志
                            <Tag color="blue" className="data-log-count-tag">{operationLogs.length} 条</Tag>
                        </h4>
                        {operationLogs.length === 0 ? (
                            <div style={{ color: 'var(--text-muted)', textAlign: 'center', padding: 20 }}>暂无操作记录，上传文档后会自动记录</div>
                        ) : (
                            <div className="data-log-list" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                                {operationLogs.slice(0, 30).map(log => (
                                    <div
                                        key={log.id}
                                        className="data-log-row"
                                        style={{
                                            display: 'flex',
                                            alignItems: 'center',
                                            gap: 10,
                                            padding: '7px 12px',
                                            fontSize: 12,
                                            '--log-accent': EVENT_COLORS[log.event_type] || '#94a3b8',
                                        }}
                                    >
                                        <span className="data-log-event-chip">
                                            {EVENT_LABELS[log.event_type] || log.event_type}
                                        </span>
                                        <span className="data-log-detail" style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--text-secondary)' }}>
                                            {log.document_name && <><Tag color="default" className="data-log-tag" style={{ fontSize: 11 }}>{log.document_name.length > 15 ? log.document_name.slice(0, 15) + '...' : log.document_name}</Tag> </>}
                                            {log.detail}
                                        </span>
                                        {log.duration > 0 && (
                                            <span className="data-log-duration" style={{ color: 'var(--text-muted)', whiteSpace: 'nowrap' }}>{log.duration}s</span>
                                        )}
                                        <span className="data-log-time" style={{ color: 'var(--text-muted)', whiteSpace: 'nowrap', fontSize: 11 }}>
                                            {log.created_at?.split(' ')[1] || ''}
                                        </span>
                                    </div>
                                ))}
                            </div>
                        )}
                    </div>
                </div>

                <div className="section-header">
                    <h3><DatabaseOutlined /> 提取数据浏览（共 {dataTotalCount} 条，{dataSummary.length} 个文档）</h3>
                    <Button className="btn-secondary" icon={<ReloadOutlined />} onClick={fetchDataSummary}>刷新</Button>
                </div>

                {/* 搜索栏 */}
                <div style={{ marginBottom: 16 }}>
                    <Input
                        placeholder="搜索文档名称..."
                        prefix={<SearchOutlined />}
                        value={dataSearchText}
                        onChange={e => handleDataSearch(e.target.value)}
                        allowClear
                        size="large"
                        style={{ maxWidth: 500 }}
                    />
                </div>

                {dataSummary.length === 0 ? (
                    <div className="empty-state">
                        <div className="empty-icon">🗂️</div>
                        <h3>暂无提取数据</h3>
                        <p>请先上传文档并进行信息提取</p>
                    </div>
                ) : (
                    <div className="data-groups">
                        {filtered.map(doc => {
                            const isExpanded = expandedDocs.has(doc.document_id);
                            const records = docRecords[doc.document_id];
                            return (
                                <div key={doc.document_id} className="data-group-panel">
                                    <div
                                        className="data-group-header"
                                        style={{ cursor: 'pointer', userSelect: 'none' }}
                                        onClick={() => handleToggleDoc(doc.document_id)}
                                    >
                                        <span className="data-group-title">
                                            {isExpanded ? '▼' : '▶'} 文档 {doc.filename}
                                        </span>
                                        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                                            <Tag color="cyan">{doc.file_type}</Tag>
                                            <Tag color="blue">{doc.count} 条数据</Tag>
                                        </div>
                                    </div>
                                    {isExpanded && (
                                        <div className="data-table-wrapper">
                                            {records?.loading ? (
                                                <div style={{ textAlign: 'center', padding: 20, color: 'var(--text-muted)' }}>加载中...</div>
                                            ) : records?.data?.length > 0 ? (
                                                <>
                                                    <table>
                                                        <thead>
                                                            <tr>
                                                                <th>类别</th>
                                                                <th>字段名</th>
                                                                <th>字段值</th>
                                                                <th>原文</th>
                                                            </tr>
                                                        </thead>
                                                        <tbody>
                                                            {records.data.map(item => (
                                                                <tr key={item.id}>
                                                                    <td><Tag color="purple">{item.category}</Tag></td>
                                                                    <td style={{ fontWeight: 500 }}>{item.field_name}</td>
                                                                    <td>{item.field_value}</td>
                                                                    <td style={{ color: 'var(--text-muted)', maxWidth: 300, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                                                        {item.source_text}
                                                                    </td>
                                                                </tr>
                                                            ))}
                                                        </tbody>
                                                    </table>
                                                    {records.totalPages > 1 && (
                                                        <div style={{ display: 'flex', justifyContent: 'center', padding: '12px 0', gap: 8 }}>
                                                            <Button size="small" disabled={records.page <= 1}
                                                                onClick={() => fetchDocRecords(doc.document_id, records.page - 1)}>上一页</Button>
                                                            <span style={{ lineHeight: '24px', color: 'var(--text-muted)', fontSize: 12 }}>
                                                                {records.page}/{records.totalPages}（共 {records.total} 条）
                                                            </span>
                                                            <Button size="small" disabled={records.page >= records.totalPages}
                                                                onClick={() => fetchDocRecords(doc.document_id, records.page + 1)}>下一页</Button>
                                                        </div>
                                                    )}
                                                </>
                                            ) : (
                                                <div style={{ textAlign: 'center', padding: 20, color: 'var(--text-muted)' }}>无数据</div>
                                            )}
                                        </div>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                )}
            </>
        );
    };

    const renderChat = () => (
        <div className="chat-layout">
            <div className={`chat-sessions-panel ${!chatPanelOpen ? 'collapsed' : ''}`}>
                <div className="chat-sessions-header">
                    {chatPanelOpen && <span>🤖 对话列表</span>}
                    <div style={{ display: 'flex', gap: 6, marginLeft: chatPanelOpen ? 0 : 'auto' }}>
                        {chatPanelOpen && (
                            <Button
                                size="small"
                                type="primary"
                                icon={<PlusOutlined />}
                                onClick={handleNewSession}
                                loading={loading.chatSessionCreate}
                            >
                                新建会话
                            </Button>
                        )}
                        <Button
                            size="small"
                            className="btn-secondary"
                            icon={chatPanelOpen ? <LeftOutlined /> : <RightOutlined />}
                            onClick={() => setChatPanelOpen((prev) => !prev)}
                            aria-label={chatPanelOpen ? '收起对话列表' : '展开对话列表'}
                        />
                    </div>
                </div>
                {chatPanelOpen && (
                    <div className="chat-sessions-list">
                        {chatSessions.length === 0 ? (
                            <div style={{ padding: 20, textAlign: 'center', color: 'var(--text-muted)', fontSize: 13 }}>
                                暂无对话，点击“新建”开始
                            </div>
                        ) : (
                            chatSessions.map((s) => (
                                <div key={s.id} className={`chat-session-item ${activeSessionId === s.id ? 'active' : ''}`}>
                                    {editingSessionId === s.id ? (
                                        <Input
                                            size="small"
                                            value={editingTitle}
                                            onChange={(e) => setEditingTitle(e.target.value)}
                                            onPressEnter={() => handleRenameSession(s.id, s.title)}
                                            onBlur={() => handleRenameSession(s.id, s.title)}
                                            autoFocus
                                            style={{ flex: 1 }}
                                            aria-label="会话标题"
                                        />
                                    ) : (
                                        <>
                                            <button
                                                type="button"
                                                className="chat-session-trigger"
                                                onClick={() => setActiveSessionId(s.id)}
                                                aria-current={activeSessionId === s.id ? 'page' : undefined}
                                                aria-label={`打开会话：${s.title}`}
                                            >
                                                <span className="session-title">{s.title}</span>
                                                <span className="session-date">{s.updated_at?.split('T')[0]}</span>
                                            </button>
                                            <div className="session-actions">
                                                <Tooltip title="重命名">
                                                    <Button
                                                        type="text"
                                                        size="small"
                                                        className="chat-session-action-btn"
                                                        icon={<EditOutlined />}
                                                        aria-label="重命名会话"
                                                        onClick={() => {
                                                            setEditingSessionId(s.id);
                                                            setEditingTitle(s.title);
                                                        }}
                                                    />
                                                </Tooltip>
                                                <Tooltip title="删除会话">
                                                    <Button
                                                        type="text"
                                                        size="small"
                                                        danger
                                                        className="chat-session-action-btn"
                                                        icon={<DeleteOutlined />}
                                                        aria-label="删除会话"
                                                        onClick={() => {
                                                            Modal.confirm({
                                                                title: '确定删除这个会话吗？',
                                                                content: '删除后将无法恢复该会话及其消息记录。',
                                                                okText: '删除',
                                                                cancelText: '取消',
                                                                okButtonProps: { danger: true },
                                                                onOk: async () => handleDeleteSession(s.id),
                                                            });
                                                        }}
                                                    />
                                                </Tooltip>
                                            </div>
                                        </>
                                    )}
                                </div>
                            ))
                        )}
                    </div>
                )}
            </div>

            <div className="chat-container">
                <div className="chat-messages" role="log" aria-live="polite" aria-relevant="additions text">
                    {chatMessages.length === 0 && (
                        <div className="empty-state">
                            <div className="empty-icon">🤖</div>
                            <h3>{activeSessionId ? '这个对话还没有消息' : '开始新对话'}</h3>
                            <p>你可以询问文档内容、搜索提取数据、进行数据分析等。</p>
                        </div>
                    )}
                    {chatMessages.map((msg, i) => (
                        <div className={`chat-message ${msg.role}`} key={i}>
                            <div className="chat-avatar">{msg.role === 'user' ? '👤' : '🤖'}</div>
                            <div className="chat-bubble">
                                {msg.role === 'assistant' ? (
                                    <Markdown remarkPlugins={[remarkGfm]}>{msg.content}</Markdown>
                                ) : (
                                    msg.content
                                )}
                            </div>
                        </div>
                    ))}
                    {loading.chat && (
                        <div className="chat-message assistant">
                            <div className="chat-avatar">🤖</div>
                            <div className="chat-bubble">
                                <div className="loading-dots">
                                    <span>•</span><span>•</span><span>•</span>
                                </div>
                            </div>
                        </div>
                    )}
                    <div ref={chatEndRef} />
                </div>
                <div className="chat-input-area">
                    <Input.TextArea
                        value={chatInput}
                        onChange={(e) => setChatInput(e.target.value)}
                        onKeyDown={(e) => {
                            if (e.key === 'Enter' && !e.shiftKey) {
                                e.preventDefault();
                                handleSendChat();
                            }
                        }}
                        placeholder="输入消息，与文档数据交互…"
                        disabled={loading.chat}
                        autoSize={{ minRows: 1, maxRows: 6 }}
                        aria-label="对话输入框"
                    />
                    <Button className="btn-primary" icon={<SendOutlined />} onClick={handleSendChat} loading={loading.chat}>
                        发送
                    </Button>
                    <Tooltip title="清除当前对话">
                        <Button
                            className="btn-secondary"
                            icon={<ClearOutlined />}
                            onClick={handleClearChat}
                            disabled={!activeSessionId}
                            aria-label="清除当前对话"
                        />
                    </Tooltip>
                </div>
            </div>
        </div>
    );

    const PAGE_CONFIG = {
        dashboard: { title: '系统概览', subtitle: '查看系统运行状态与快速概览', render: renderDashboard },
        documents: { title: '文档管理', subtitle: '上传、解析和管理文档文件', render: renderDocuments },
        tables: { title: '表格自动填写', subtitle: '上传模板表格，系统自动提取并填写数据', render: renderTablesV2 },
        data: { title: '数据浏览', subtitle: '查看系统提取出的结构化数据', render: renderData },
        docops: { title: '文档操作', subtitle: '通过自然语言编辑、排版和处理文档', render: () => <DocEditor /> },
        chat: { title: '智能交互', subtitle: '通过自然语言与文档数据交互', render: renderChat },
    };

    const APP_PAGE_CONFIG = {
        dashboard: { title: '系统概览', subtitle: '查看系统运行状态、OCR 监控与整体趋势', render: renderDashboardOverviewV2 },
        gettingStarted: { title: '开始使用', subtitle: '从这里选择快捷填表或高级模式，快速开始你的任务', render: renderGettingStartedPage },
        quickFill: { title: '快捷填表', subtitle: '一次上传模板和源文档，手动提取并填写表格', render: renderQuickFillPage },
        advanced: { title: '高级模式', subtitle: '在一个页面里管理文档库，并使用已提取文档完成高级填表', render: renderAdvancedModePage },
        docops: { title: '文档操作', subtitle: '通过自然语言编辑、润色、整理和导出文档', render: () => <DocEditor /> },
        chat: { title: '智能交互', subtitle: '直接提问，查看文档内容、摘要和结构化数据', render: renderChat },
        data: { title: '数据浏览', subtitle: '查看系统提取出的结构化数据和原始来源', render: renderData },
    };
    const currentPage = APP_PAGE_CONFIG[activePage] || APP_PAGE_CONFIG.gettingStarted;

    return (
        <div className="app-layout">
            {/* Mobile menu button */}
            <button className="mobile-menu-btn" onClick={() => setSidebarOpen(true)}>
                <MenuOutlined />
            </button>

            {/* Sidebar overlay */}
            <div
                className={`sidebar-overlay ${sidebarOpen ? 'visible' : ''}`}
                onClick={() => setSidebarOpen(false)}
            />

            {/* Sidebar */}
            <div className={`sidebar ${sidebarOpen ? 'open' : ''} ${sidebarCollapsed ? 'collapsed' : ''}`}>
                <div className="sidebar-logo">
                    <div className="logo-icon">⚡</div>
                    {!sidebarCollapsed && (
                        <div>
                            <h1>DocFusion</h1>
                            <div className="version">v2.2 · 多模型智能驱动</div>
                        </div>
                    )}
                </div>

                <nav className="sidebar-nav">
                    {APP_NAV_SECTIONS.map(section => (
                        <div key={section.key} className="nav-section">
                            {!sidebarCollapsed && <div className="nav-section-label">{section.label}</div>}
                            {section.items.map(itemKey => {
                                const item = APP_NAV_ITEMS.find(navItem => navItem.key === itemKey);
                                if (!item) return null;

                                return (
                                    <div
                                        key={item.key}
                                        className={`nav-item ${activePage === item.key ? 'active' : ''}`}
                                        onClick={() => {
                                            setActivePage(item.key);
                                            if (item.key === 'advanced') {
                                                setAdvancedModeTab('library');
                                            }
                                            setSidebarOpen(false);
                                        }}
                                    >
                                        <span className="nav-icon">{item.icon}</span>
                                        <span className="nav-text">{item.label}</span>
                                    </div>
                                );
                            })}
                        </div>
                    ))}
                </nav>

                <div className="sidebar-footer">
                    <button className="sidebar-collapse-btn" onClick={() => setSidebarCollapsed(c => !c)}>
                        {sidebarCollapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
                        {!sidebarCollapsed && <span>收起侧栏</span>}
                    </button>
                    {!sidebarCollapsed && (
                        <div className="sidebar-stats">
                            <div className="stat-mini">
                                <div className="stat-value">{stats.total_documents}</div>
                                <div className="stat-label">文档</div>
                            </div>
                            <div className="stat-mini">
                                <div className="stat-value">{stats.total_extracted_data}</div>
                                <div className="stat-label">数据</div>
                            </div>
                        </div>
                    )}
                </div>
            </div>

            {/* Main Content */}
            <div className="main-content">
                <div className="page-header">
                    <div className="page-header-main">
                        <h2>{currentPage.title}</h2>
                        <div className="subtitle">{currentPage.subtitle}</div>
                    </div>
                    <div className="page-header-actions">
                        <div className="theme-switcher">
                            <span className="theme-switcher-label"><BgColorsOutlined /> 主题</span>
                            <Select
                                value={themeMode}
                                onChange={setThemeMode}
                                size="small"
                                popupMatchSelectWidth={false}
                                className="theme-select"
                                options={[
                                    { value: 'light', label: '浅色' },
                                    { value: 'dark', label: '深色' },
                                    { value: 'system', label: '跟随系统' },
                                ]}
                            />
                        </div>
                    </div>
                </div>
                <div className="page-body">
                    {currentPage.render()}
                </div>
            </div>

            <Modal
                title="重命名填表结果"
                open={!!renameFillTarget}
                onCancel={() => {
                    setRenameFillTarget(null);
                    setRenameFillValue('');
                }}
                onOk={handleRenameFill}
                okText="保存"
                cancelText="取消"
                confirmLoading={loading.renameFill}
                destroyOnClose
            >
                <p style={{ color: 'var(--text-secondary)', marginBottom: 12, lineHeight: 1.7 }}>
                    默认会使用系统生成的文件名。需要时，你可以在下载前手动改成更清晰的名称。
                </p>
                <Input
                    value={renameFillValue}
                    onChange={(e) => setRenameFillValue(e.target.value)}
                    onPressEnter={handleRenameFill}
                    placeholder="例如：2025年环境监测数据_已填写.xlsx"
                    autoFocus
                />
            </Modal>

            <Modal
                title={quickStrategyPreview?.headline || '选择填写方式'}
                open={quickStrategyModalOpen}
                onCancel={() => setQuickStrategyModalOpen(false)}
                footer={null}
                destroyOnClose
            >
                <div className="strategy-modal-body">
                    <p className="strategy-modal-reason">
                        {quickStrategyPreview?.reason || '系统检测到这次填写有两种合理方式，你可以先选一种再继续。'}
                    </p>
                    {renderStrategyOptionCards(
                        quickStrategyPreview,
                        selectedQuickStrategyOptionId,
                        setSelectedQuickStrategyOptionId,
                    )}
                    <div className="strategy-modal-actions">
                        <Button className="btn-secondary" onClick={() => setQuickStrategyModalOpen(false)}>
                            取消
                        </Button>
                        <Button
                            className="btn-primary"
                            loading={loading.quickFill}
                            onClick={() => submitQuickFill()}
                        >
                            按这个方式继续
                        </Button>
                    </div>
                </div>
            </Modal>

            <Modal
                title={deleteDocTarget ? `删除文档：${deleteDocTarget.filename}` : '删除文档'}
                open={!!deleteDocTarget}
                onCancel={() => setDeleteDocTarget(null)}
                footer={null}
                destroyOnClose
            >
                <p style={{ color: 'var(--text-secondary)', marginBottom: 16 }}>
                    请选择删除方式：仅删除当前版本，或删除整条版本链。
                </p>
                <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
                    <Button onClick={() => setDeleteDocTarget(null)}>取消</Button>
                    <Button
                        danger
                        loading={loading.deleteDoc}
                        onClick={async () => {
                            if (!deleteDocTarget) return;
                            await handleDeleteDoc(deleteDocTarget.id, 'current');
                            setDeleteDocTarget(null);
                        }}
                    >
                        删除当前版本
                    </Button>
                    <Button
                        type="primary"
                        danger
                        loading={loading.deleteDoc}
                        onClick={async () => {
                            if (!deleteDocTarget) return;
                            await handleDeleteDoc(deleteDocTarget.id, 'all');
                            setDeleteDocTarget(null);
                        }}
                    >
                        删除整条版本链
                    </Button>
                </div>
            </Modal>

            <Modal
                title={docVersionTarget ? `${docVersionTarget.filename} · 版本历史` : '版本历史'}
                open={docVersionModalOpen}
                onCancel={() => {
                    setDocVersionModalOpen(false);
                    setDocVersionTarget(null);
                    setDocVersions([]);
                    setDocVersionDiff('');
                }}
                footer={null}
                width={920}
                destroyOnClose
            >
                <div style={{ marginBottom: 12, display: 'flex', gap: 8, justifyContent: 'space-between', alignItems: 'center' }}>
                    <div style={{ color: 'var(--text-secondary)', fontSize: 13 }}>
                        当前共 {docVersions.length} 个版本
                    </div>
                    <Button size="small" onClick={() => docVersionTarget && loadDocVersions(docVersionTarget.id)} loading={docVersionsLoading}>
                        刷新
                    </Button>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12, marginBottom: 12 }}>
                    <div>
                        <div style={{ marginBottom: 6, fontSize: 12, color: 'var(--text-muted)' }}>对比起点</div>
                        <select
                            value={docDiffFromId || ''}
                            onChange={(e) => setDocDiffFromId(Number(e.target.value))}
                            style={{ width: '100%', padding: '8px', borderRadius: 8 }}
                        >
                            {docVersions.map(v => (
                                <option key={`from-${v.id}`} value={v.id}>
                                    v{v.version_no} · {v.created_at?.replace('T', ' ').slice(0, 19)}
                                </option>
                            ))}
                        </select>
                    </div>
                    <div>
                        <div style={{ marginBottom: 6, fontSize: 12, color: 'var(--text-muted)' }}>对比终点</div>
                        <select
                            value={docDiffToId || ''}
                            onChange={(e) => setDocDiffToId(Number(e.target.value))}
                            style={{ width: '100%', padding: '8px', borderRadius: 8 }}
                        >
                            {docVersions.map(v => (
                                <option key={`to-${v.id}`} value={v.id}>
                                    v{v.version_no} · {v.created_at?.replace('T', ' ').slice(0, 19)}
                                </option>
                            ))}
                        </select>
                    </div>
                </div>
                <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 12 }}>
                    <Button onClick={handleCompareDocVersions} disabled={!docDiffFromId || !docDiffToId}>
                        查看差异
                    </Button>
                </div>
                {docVersionDiff && (
                    <pre style={{
                        background: 'rgba(0,0,0,0.25)',
                        border: '1px solid var(--border)',
                        padding: 12,
                        borderRadius: 8,
                        maxHeight: 240,
                        overflow: 'auto',
                        whiteSpace: 'pre-wrap',
                        marginBottom: 12,
                        fontSize: 12,
                    }}>{docVersionDiff}</pre>
                )}

                <div style={{ maxHeight: 320, overflow: 'auto', display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {docVersions.map(v => (
                        <div
                            key={v.id}
                            style={{
                                border: '1px solid var(--border)',
                                borderRadius: 10,
                                padding: 10,
                                display: 'flex',
                                alignItems: 'center',
                                justifyContent: 'space-between',
                                gap: 8,
                            }}
                        >
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                                <Tag color={v.is_current ? 'green' : 'blue'}>
                                    {v.is_current ? `v${v.version_no} (当前)` : `v${v.version_no}`}
                                </Tag>
                                <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
                                    {v.created_at?.replace('T', ' ').slice(0, 19)}
                                </span>
                                <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>{v.trigger || 'unknown'}</span>
                            </div>
                            <Button
                                size="small"
                                disabled={v.is_current}
                                loading={loading.docRollback}
                                onClick={() => handleRollbackDocVersion(v.id)}
                            >
                                回滚到此版本
                            </Button>
                        </div>
                    ))}
                    {docVersions.length === 0 && (
                        <div style={{ textAlign: 'center', color: 'var(--text-muted)', padding: 20 }}>暂无版本记录</div>
                    )}
                </div>
            </Modal>

            {/* Document Detail Modal */}
            <Modal
                title={docDetail?.filename || '文档详情'}
                open={!!selectedDoc}
                onCancel={() => { setSelectedDoc(null); setDocDetail(null); }}
                footer={null}
                width={800}
                styles={{ body: { maxHeight: '70vh', overflow: 'auto' } }}
            >
                {docDetail && (
                    <>
                        <div style={{ marginBottom: 16, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                            <Tag color="blue">{docDetail.file_type.toUpperCase()}</Tag>
                            <Tag color={STATUS_MAP[docDetail.status]?.color}>{STATUS_MAP[docDetail.status]?.text}</Tag>
                            <span style={{ color: 'var(--text-muted)', fontSize: 12 }}>{formatBytes(docDetail.file_size)}</span>
                        </div>

                        <h4 style={{ marginBottom: 8, fontSize: 14 }}>文档内容</h4>
                        <div className="doc-detail-text">
                            {docDetail.text_content || '暂无解析内容'}
                        </div>

                        {docDetail.extracted_data?.length > 0 && (
                            <div className="extracted-data-section">
                                <h4>提取数据 ({docDetail.extracted_data.length} 条)</h4>
                                <div className="data-table-wrapper">
                                    <table>
                                        <thead>
                                            <tr><th>类别</th><th>字段名</th><th>字段值</th></tr>
                                        </thead>
                                        <tbody>
                                            {docDetail.extracted_data.map(item => (
                                                <tr key={item.id}>
                                                    <td><Tag color="purple">{item.category}</Tag></td>
                                                    <td style={{ fontWeight: 500 }}>{item.field_name}</td>
                                                    <td>{item.field_value}</td>
                                                </tr>
                                            ))}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        )}
                    </>
                )}
            </Modal>
        </div>
    );
}




