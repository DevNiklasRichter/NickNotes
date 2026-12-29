import { useEffect, useState } from 'react';
import { apiRequest } from '../app/AppShared';
import type { ImportPreviewResponse, ImportResponse, ImportStatusResponse } from '../contracts/apiContracts';

export type ImportOperation = 'picker' | 'preview' | 'import' | null;

/** Only finished sources are listed; each needs a reader in the backend and a file dialog entry in main.mjs. */
const IMPORT_SOURCES = [
    {
        kind: 'markdown',
        name: 'Obsidian',
        title: 'Obsidian und Markdown',
        unit: 'Notizen',
        description: 'Ein Obsidian-Vault oder ein Ordner mit Markdown-Dateien, z. B. aus Joplin, Bear oder Typora.',
        steps: [
            'Obsidian: Es ist kein Export nötig, der Vault-Ordner reicht.',
            'Andere Programme: als „Markdown“ (bei Joplin „Markdown + Front Matter“) in einen Ordner exportieren.',
            'Den Ordner hier auswählen. Er wird nur gelesen.',
        ],
        chooseLabel: 'Ordner wählen',
        folder: true,
        fileHint: ['Ordner', 'Ordner'],
        confirm: '',
        preparing: 'Die Notizen werden gelesen ...',
    },
    {
        kind: 'notion',
        name: 'Notion',
        title: 'Notion',
        unit: 'Seiten',
        description: 'Der HTML-Export aus Notion als ZIP-Datei.',
        steps: [
            'In Notion „Einstellungen → Allgemein → Gesamten Workspace-Inhalt exportieren“ wählen.',
            'Als Format „HTML“ nehmen (nicht „Markdown & CSV“), alles einschließen und „Ordner für Unterseiten“ einschalten.',
            'Die heruntergeladene ZIP-Datei hier auswählen, ohne sie zu entpacken.',
        ],
        chooseLabel: 'ZIP wählen',
        folder: false,
        fileHint: ['ZIP-Datei', 'ZIP-Dateien'],
        confirm: '',
        preparing: 'Die Seiten werden gelesen ...',
    },
    {
        kind: 'evernote',
        name: 'Evernote',
        title: 'Evernote',
        unit: 'Notizen',
        description: 'Notizbücher als ENEX-Dateien (.enex).',
        steps: [
            'In Evernote ein Notizbuch mit der rechten Maustaste anklicken und „Notizbuch exportieren“ wählen.',
            'Als Format „ENEX“ nehmen und alle Attribute mit exportieren. Der Dateiname wird zum Ordnernamen.',
            'Alle Dateien hier zusammen auswählen, damit Links zwischen Notizbüchern aufgelöst werden.',
        ],
        chooseLabel: 'Dateien wählen',
        folder: false,
        fileHint: ['ENEX-Datei', 'ENEX-Dateien'],
        confirm: '',
        preparing: 'Die Notizbücher werden gelesen ...',
    },
    {
        kind: 'keep',
        name: 'Google Keep',
        title: 'Google Keep',
        unit: 'Notizen',
        description: 'Ein Google-Takeout als ZIP-Datei.',
        steps: [
            'Auf takeout.google.com nur „Keep“ auswählen und als Format ZIP nehmen.',
            'Den Export herunterladen. Bei mehreren Teilen alle herunterladen.',
            'Alle ZIP-Dateien hier zusammen auswählen, ohne sie zu entpacken.',
        ],
        chooseLabel: 'ZIP wählen',
        folder: false,
        fileHint: ['ZIP-Datei', 'ZIP-Dateien'],
        confirm: '',
        preparing: 'Die Notizen werden gelesen ...',
    },
    {
        kind: 'onenote',
        name: 'OneNote',
        title: 'OneNote',
        unit: 'Seiten',
        description: 'Notizbücher als OneNote-Paket (.onepkg). Benötigt OneNote Desktop auf diesem Rechner.',
        steps: [
            'In OneNote für Windows „Datei → Exportieren → Notizbuch“ wählen.',
            'Als Format „OneNote-Paket (*.onepkg)“ speichern.',
            'Die Datei hier auswählen.',
        ],
        chooseLabel: 'Dateien wählen',
        folder: false,
        fileHint: ['.onepkg-Datei', '.onepkg-Dateien'],
        confirm: 'Der Import von .onepkg-Dateien benötigt OneNote Desktop. OneNote kann während des Imports sichtbar geöffnet werden. Import fortsetzen?',
        preparing: 'OneNote bereitet die Seiten vor ...',
    },
] as const;

type ImportSource = (typeof IMPORT_SOURCES)[number];

type ImportPanelProps = {
    hidden: boolean;
    backendUrl: string;
    vaultLoaded: boolean;
    operation: ImportOperation;
    onOperationChange: (operation: ImportOperation) => void;
    /** True while another action of the settings dialog blocks a new import step. */
    isBlocked: () => boolean;
    onImportComplete: (response: ImportResponse, sourceName: string) => void;
    onShowImported: (notePath: string) => void;
};

const errorText = (caught: unknown): string => (caught instanceof Error && caught.message) || 'Unbekannter Fehler.';

export function ImportPanel({ hidden, backendUrl, vaultLoaded, operation, onOperationChange, isBlocked, onImportComplete, onShowImported }: ImportPanelProps) {
    const [source, setSource] = useState<ImportSource>(IMPORT_SOURCES[0]);
    const [sourcePaths, setSourcePaths] = useState<string[]>([]);
    const [targetFolder, setTargetFolder] = useState<string>(IMPORT_SOURCES[0].name);
    const [targetEdited, setTargetEdited] = useState(false);
    const [tagsFromSelects, setTagsFromSelects] = useState(true);
    const [preview, setPreview] = useState<ImportPreviewResponse | null>(null);
    const [status, setStatus] = useState<ImportStatusResponse | null>(null);
    const [result, setResult] = useState<ImportResponse['import'] | null>(null);
    const [error, setError] = useState('');
    const pending = operation !== null;
    const locked = !vaultLoaded || pending;

    useEffect(() => {
        if (operation !== 'import') return;
        let cancelled = false;
        const poll = async () => {
            try {
                const next = await apiRequest<ImportStatusResponse>(backendUrl, '/imports/status');
                if (!cancelled) setStatus(next);
            } catch {
                // The import request itself reports the error; polling only feeds the progress bar.
            }
        };
        void poll();
        const timer = window.setInterval(() => void poll(), 500);
        return () => {
            cancelled = true;
            window.clearInterval(timer);
        };
    }, [backendUrl, operation]);

    const reset = () => {
        setPreview(null);
        setStatus(null);
        setResult(null);
        setError('');
    };
    const selectSource = (next: ImportSource) => {
        if (next.kind === source.kind) return;
        setSource(next);
        setSourcePaths([]);
        setTargetFolder(next.name);
        setTargetEdited(false);
        reset();
    };
    const run = async (next: Exclude<ImportOperation, null>, action: () => Promise<void>) => {
        if (isBlocked()) return;
        onOperationChange(next);
        try {
            await action();
        } catch (caught) {
            setError(errorText(caught));
            setStatus(null);
        } finally {
            onOperationChange(null);
        }
    };
    const request = () => JSON.stringify({ kind: source.kind, sourcePaths, targetFolder, options: source.kind === 'notion' ? { tagsFromSelects } : {} });

    const chooseSources = () => run('picker', async () => {
        const selected = await window.nicknotes?.selectImportSources?.(source.kind);
        if (!selected?.length) return;
        setSourcePaths((previous) => source.folder ? selected.slice(0, 1) : [...previous, ...selected.filter((path) => !previous.includes(path))]);
        if (!targetEdited) setTargetFolder(source.name);
        reset();
    });
    const loadPreview = () => run('preview', async () => {
        reset();
        const next = await apiRequest<ImportPreviewResponse>(backendUrl, '/imports/preview', { method: 'POST', body: request() });
        setPreview(next);
        // A folder turns out to be plain Markdown only once it has been read.
        if (!targetEdited && next.sourceName) setTargetFolder(next.sourceName);
    });
    const startImport = async () => {
        if (isBlocked() || (source.confirm && !window.confirm(source.confirm))) return;
        await run('import', async () => {
            reset();
            const response = await apiRequest<ImportResponse>(backendUrl, '/imports/start', { method: 'POST', body: request() });
            setStatus(null);
            setResult(response.import);
            onImportComplete(response, source.name);
        });
    };

    const percent = status && status.total > 0 ? Math.max(0, Math.min(100, Math.round((status.processed / status.total) * 100))) : null;
    const warnings = result?.warnings ?? [];
    const firstNote = result?.createdNotes?.[0];
    const summary = result
        ? [
            `${result.importedNotes} ${source.unit} importiert`,
            `${result.mediaFiles} Medien`,
            result.skippedDuplicates ? `${result.skippedDuplicates} übersprungen (bereits vorhanden)` : '',
            result.skippedNotes ? `${result.skippedNotes} nicht lesbar` : '',
            warnings.length ? `${warnings.length} ${warnings.length === 1 ? 'Hinweis' : 'Hinweise'}` : '',
        ].filter(Boolean).join(', ')
        : '';

    return (
        <section className="settings-block" hidden={hidden}>
            <div className="import-tool-panel">
                <div className="import-source-options" role="group" aria-label="Quelle">
                    {IMPORT_SOURCES.map((entry) => (
                        <button key={entry.kind} type="button" aria-pressed={entry.kind === source.kind} onClick={() => selectSource(entry)} disabled={pending}>
                            <strong>{entry.title}</strong>
                            <small>{entry.description}</small>
                        </button>
                    ))}
                </div>

                <div className="import-tool-header">
                    <div>
                        <strong>So exportierst du</strong>
                        <ol className="import-steps">
                            {source.steps.map((step) => <li key={step}>{step}</li>)}
                        </ol>
                    </div>
                    <button type="button" onClick={() => void chooseSources()} disabled={locked}>{source.chooseLabel}</button>
                </div>

                {sourcePaths.length ? (
                    <div className="import-source-list">
                        {sourcePaths.map((path) => (
                            <div key={path} className="import-source-row">
                                <span data-tooltip={path}>{path}</span>
                                <button type="button" onClick={() => { setSourcePaths((previous) => previous.filter((item) => item !== path)); reset(); }} disabled={pending}>
                                    Entfernen
                                </button>
                            </div>
                        ))}
                    </div>
                ) : null}

                {source.kind === 'notion' ? (
                    <label className="import-option">
                        <input type="checkbox" checked={tagsFromSelects} disabled={pending} onChange={(event) => { setTagsFromSelects(event.target.checked); reset(); }} />
                        <span>Auswahlfelder als Tags übernehmen</span>
                    </label>
                ) : null}

                <div className="import-actions">
                    <button type="button" onClick={() => void loadPreview()} disabled={locked || sourcePaths.length === 0}>Vorschau</button>
                </div>

                {preview ? (
                    <div className="import-preview-box">
                        <div className="import-preview-stats">
                            <span>{preview.sources.length} {source.fileHint[preview.sources.length === 1 ? 0 : 1]}</span>
                            <span>{preview.notes === null ? `${source.unit} werden beim Import ermittelt` : `${preview.notes} ${source.unit}`}</span>
                            {preview.attachments === null ? null : <span>{preview.attachments} Anhänge</span>}
                            {preview.tags === null ? null : <span>{preview.tags} Tags</span>}
                        </div>
                        {preview.warnings.length ? (
                            <ul className="import-warning-list">
                                {preview.warnings.slice(0, 6).map((warning) => <li key={warning}>{warning}</li>)}
                            </ul>
                        ) : null}
                    </div>
                ) : null}

                <label htmlFor="settings-import-target">Zielordner in der NoteBase</label>
                <input id="settings-import-target" value={targetFolder} onChange={(event) => { setTargetFolder(event.target.value); setTargetEdited(true); }} placeholder="Leer lassen für oberste Ebene" disabled={locked}/>
                <div className="import-actions">
                    <button type="button" className="primary" onClick={() => void startImport()} disabled={locked || sourcePaths.length === 0}>
                        {operation === 'import' ? 'Wird importiert …' : 'Import starten'}
                    </button>
                </div>

                {operation === 'import' ? (
                    <div className="launch-progress">
                        <div className="launch-progress-header">
                            <span>{status?.phase || 'Import wird vorbereitet ...'}</span>
                            <strong>{percent === null ? '...' : `${percent}%`}</strong>
                        </div>
                        <div className={`launch-progress-track ${percent === null ? 'indeterminate' : ''}`}>
                            <span style={{ width: percent === null ? '42%' : `${percent}%` }}/>
                        </div>
                        <p className="launch-progress-meta">{status && status.total > 0 ? `${status.processed} von ${status.total}` : source.preparing}</p>
                        {status?.currentPath ? <p className="launch-progress-path">{status.currentPath}</p> : null}
                    </div>
                ) : null}

                {result ? (
                    <div className="import-preview-box" role="status">
                        <p className="launch-message">Import abgeschlossen: {summary}.</p>
                        {warnings.length ? (
                            <ul className="import-warning-list">
                                {warnings.slice(0, 8).map((warning, index) => <li key={`${index}-${warning}`}>{warning}</li>)}
                                {warnings.length > 8 ? <li>Weitere {warnings.length - 8} Hinweise stehen im Importbericht (.system/imports/{source.kind}).</li> : null}
                            </ul>
                        ) : null}
                        {firstNote ? (
                            <div className="import-actions">
                                <button type="button" onClick={() => onShowImported(firstNote)}>
                                    {result.targetFolder ? `Ordner „${result.targetFolder}“ anzeigen` : 'Importierte Notizen anzeigen'}
                                </button>
                            </div>
                        ) : null}
                    </div>
                ) : null}
                {error ? <p className="launch-error" role="alert">{error}</p> : null}
            </div>
        </section>
    );
}
