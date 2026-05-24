import axios from 'axios';

const API_BASE = '/api';

const api = axios.create({
    baseURL: API_BASE,
    timeout: 120000,
});

// ==================== Documents ====================

export const uploadDocuments = (files, extractProfile = 'balanced', requestConfig = {}) => {
    const formData = new FormData();
    files.forEach(file => {
        formData.append('files', file);
    });
    return api.post('/documents/upload', formData, {
        params: { extract_profile: extractProfile },
        headers: { 'Content-Type': 'multipart/form-data' },
        ...requestConfig,
    });
};

export const getDocuments = () => api.get('/documents');
export const getDocument = (id) => api.get(`/documents/${id}`);
export const deleteDocument = (id, mode = 'all') => api.delete(`/documents/${id}`, { params: { mode } });
export const extractDocument = (id, extractProfile = 'balanced') =>
    api.post(`/documents/${id}/extract`, null, { params: { extract_profile: extractProfile } });
export const extractAllDocuments = (extractProfile = 'balanced') =>
    api.post('/documents/extract-all', null, { params: { extract_profile: extractProfile } });

export const getDocumentVersions = (docId) => api.get(`/documents/${docId}/versions`);
export const getDocumentVersionDiff = (docId, fromId, toId) =>
    api.get(`/documents/${docId}/versions/diff`, { params: { from_id: fromId, to_id: toId } });
export const rollbackDocumentVersion = (docId, versionId) =>
    api.post(`/documents/${docId}/versions/${versionId}/rollback`);

export const getAllExtractedData = (page = 1, pageSize = 50, keyword = '', documentId = null) => {
    const params = { page, page_size: pageSize };
    if (keyword) params.keyword = keyword;
    if (documentId) params.document_id = documentId;
    return api.get('/documents/extracted-data/all', { params });
};

export const getExtractedDataSummary = () => api.get('/documents/extracted-data/summary');
export const getExtractionProgress = () => api.get('/documents/extraction-progress');
export const getAccuracyStats = () => api.get('/documents/accuracy-stats');
export const getOperationLogs = (limit = 100) => api.get('/documents/operation-logs', { params: { limit } });
export const getOcrStrategyStats = (days = 30, limit = 500) =>
    api.get('/documents/ocr-strategy-stats', { params: { days, limit } });

// ==================== Table Fill ====================

export const uploadAndFillTable = (
    file,
    docIds = null,
    fillStrategy = 'auto',
    headerMatchMode = 'expanded',
    constraintText = '',
    constraintFile = null,
    mergePolicy = 'auto',
    executionPlan = null,
    requestConfig = {},
) => {
    const formData = new FormData();
    formData.append('file', file);
    if (docIds && docIds.length > 0) {
        formData.append('doc_ids', JSON.stringify(docIds));
    }
    formData.append('fill_strategy', fillStrategy);
    formData.append('header_match_mode', headerMatchMode);
    formData.append('merge_policy', mergePolicy);
    if (executionPlan) {
        formData.append('execution_plan', JSON.stringify(executionPlan));
    }
    if (constraintText) {
        formData.append('constraint_text', constraintText);
    }
    if (constraintFile) {
        formData.append('constraint_file', constraintFile);
    }
    return api.post('/tables/upload-and-fill', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: 180000,
        ...requestConfig,
    });
};

export const previewFillStrategy = (
    templateFile,
    sourceFiles = null,
    docIds = null,
    constraintText = '',
    constraintFile = null,
    mergePolicy = 'auto',
    requestConfig = {},
) => {
    const formData = new FormData();
    formData.append('template_file', templateFile);
    if (sourceFiles && sourceFiles.length > 0) {
        sourceFiles.forEach(file => {
            formData.append('source_files', file);
        });
    }
    if (docIds && docIds.length > 0) {
        formData.append('doc_ids', JSON.stringify(docIds));
    }
    formData.append('merge_policy', mergePolicy);
    if (constraintText) {
        formData.append('constraint_text', constraintText);
    }
    if (constraintFile) {
        formData.append('constraint_file', constraintFile);
    }
    return api.post('/tables/strategy-preview', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: 120000,
        ...requestConfig,
    });
};

export const uploadDocumentsAndFill = (
    templateFile,
    sourceFiles,
    extractProfile = 'balanced',
    fillStrategy = 'auto',
    headerMatchMode = 'expanded',
    constraintText = '',
    constraintFile = null,
    mergePolicy = 'auto',
    executionPlan = null,
    requestConfig = {},
) => {
    const formData = new FormData();
    formData.append('template_file', templateFile);
    sourceFiles.forEach(file => {
        formData.append('source_files', file);
    });
    formData.append('extract_profile', extractProfile);
    formData.append('fill_strategy', fillStrategy);
    formData.append('header_match_mode', headerMatchMode);
    formData.append('merge_policy', mergePolicy);
    if (executionPlan) {
        formData.append('execution_plan', JSON.stringify(executionPlan));
    }
    if (constraintText) {
        formData.append('constraint_text', constraintText);
    }
    if (constraintFile) {
        formData.append('constraint_file', constraintFile);
    }
    return api.post('/tables/upload-documents-and-fill', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: 180000,
        ...requestConfig,
    });
};

export const getTableFillProgress = (progressKey) => api.get(`/tables/fill-progress/${progressKey}`);
export const downloadFilledTable = (recordId) => `${API_BASE}/tables/download/${recordId}`;
export const getFillHistory = (limit = 120, offset = 0) => api.get('/tables/history', { params: { limit, offset } });
export const renameFillRecord = async (recordId, outputFilename) => {
    try {
        return await api.put(`/tables/history/${recordId}`, { output_filename: outputFilename });
    } catch (error) {
        const status = error?.response?.status;
        if (status && ![404, 405, 501].includes(status)) {
            throw error;
        }
        return api.post(`/tables/history/${recordId}/rename`, { output_filename: outputFilename });
    }
};
export const deleteFillRecord = (recordId) => api.delete(`/tables/history/${recordId}`);
export const cancelFillTask = (recordId) => api.post(`/tables/history/${recordId}/cancel`);

// ==================== Chat ====================

export const getChatSessions = () => api.get('/chat/sessions');
export const createChatSession = () => api.post('/chat/sessions');
export const renameChatSession = (sessionId, title) => api.put(`/chat/sessions/${sessionId}`, { title });
export const deleteChatSession = (sessionId) => api.delete(`/chat/sessions/${sessionId}`);
export const sendChatMessage = (message, sessionId = null) => api.post('/chat', { message, session_id: sessionId });
export const getChatHistory = (sessionId = null) =>
    api.get('/chat/history', { params: sessionId ? { session_id: sessionId } : {} });
export const clearChatHistory = (sessionId = null) =>
    api.delete('/chat/history', { params: sessionId ? { session_id: sessionId } : {} });

// ==================== Doc Ops ====================

export const executeDocOp = (instruction, htmlContent, selectionText = '', editorDocumentId = null) =>
    api.post('/doc-ops/execute', {
        instruction,
        html_content: htmlContent,
        selection_text: selectionText,
        editor_document_id: editorDocumentId,
    });
export const getDocOpJob = (jobId) => api.get(`/doc-ops/jobs/${jobId}`);
export const getDocOpJobEventsUrl = (jobId) => `${API_BASE}/doc-ops/jobs/${jobId}/events`;

export const importDocx = (file) => {
    const formData = new FormData();
    formData.append('file', file);
    return api.post('/doc-ops/import-docx', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

export const importEditorFile = (file, mode = '') => {
    const formData = new FormData();
    formData.append('file', file);
    if (mode) formData.append('mode', mode);
    return api.post('/doc-ops/import-file', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
    });
};

export const exportDocx = (html, filename = '导出文档.docx', editorDocumentId = null) =>
    api.post('/doc-ops/export-docx', { html, filename, editor_document_id: editorDocumentId }, { responseType: 'blob' });

export const exportEditorFile = (html, filename = '', editorDocumentId = null, targetFormat = '', pdfAnnotations = []) =>
    api.post('/doc-ops/export-file', {
        html,
        filename,
        editor_document_id: editorDocumentId,
        target_format: targetFormat,
        pdf_annotations: pdfAnnotations,
    }, { responseType: 'blob' });

export const openEditorDocument = (payload) => api.post('/doc-ops/editor/open', payload);
export const getEditorVersions = (editorDocumentId) => api.get(`/doc-ops/editor/${editorDocumentId}/versions`);
export const saveEditorVersionManual = (editorDocumentId, htmlContent, note = '') =>
    api.post(`/doc-ops/editor/${editorDocumentId}/versions/manual`, { html_content: htmlContent, note });
export const updateEditorSettings = (editorDocumentId, payload) =>
    api.post(`/doc-ops/editor/${editorDocumentId}/settings`, payload);
export const getEditorVersionDiff = (editorDocumentId, fromId, toId) =>
    api.get(`/doc-ops/editor/${editorDocumentId}/versions/diff`, { params: { from_id: fromId, to_id: toId } });
export const rollbackEditorVersion = (editorDocumentId, versionId) =>
    api.post(`/doc-ops/editor/${editorDocumentId}/versions/${versionId}/rollback`);

// ==================== System ====================

export const getStats = () => api.get('/stats');
export const healthCheck = () => api.get('/health');

export default api;
