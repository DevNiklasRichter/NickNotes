import {RecoveryPanel} from './RecoveryPanel';
import { AgentConnections } from './AgentConnections';
import { DesktopIntegration } from './DesktopIntegration';
import { useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react';
import {createPortal} from 'react-dom';
import {trapDialogTab, useDialogFocus} from '../ui/useDialogFocus';
import './SettingsEditorPanel.css';
import type { ImportResponse } from '../contracts/apiContracts';
import { ImportPanel, type ImportOperation } from './ImportPanel';
import type { ExplorerOptions } from '../explorer/types';
import { LucideNamedIcon } from '../icons/lucideCatalog';
type ThemeMode = 'light' | 'dark';
type StatusBarPrefs = {
    showNoteBaseName: boolean;
    showOpenTasks: boolean;
    showDueToday: boolean;
    showTotalNotes: boolean;
    showStateMessage: boolean;
};
type TaskFeatureSettings = {
    advancedTaskHandling: boolean;
    taskTimeManagement: boolean;
};
type SettingsEditorPanelProps = {
    initialSection?: SettingsSectionId;
    theme: ThemeMode;
    backendUrl: string;
    vaultLoaded: boolean;
    sidebarOpen: boolean;
    explorerOptions: ExplorerOptions;
    statusBarPrefs: StatusBarPrefs;
    taskFeatureSettings: TaskFeatureSettings;
    settingsDirty: boolean;
    saving: boolean;
    saveError: string;
    suspended: boolean;
    onClose: () => void;
    setSidebarOpen: Dispatch<SetStateAction<boolean>>;
    setExplorerOptions: Dispatch<SetStateAction<ExplorerOptions>>;
    setStatusBarPrefs: Dispatch<SetStateAction<StatusBarPrefs>>;
    setTaskFeatureSettings: Dispatch<SetStateAction<TaskFeatureSettings>>;
    onThemeChange: (theme: ThemeMode) => void;
    onSave: () => void;
    onDiscard: () => void;
    onImportComplete: (response: ImportResponse, sourceName: string) => void;
    onShowImported: (notePath: string) => void;
};
type SettingsSectionId = 'agents' | 'general' | 'appearance' | 'imports' | 'layout' | 'explorer' | 'statusbar' | 'tasks';
const SETTINGS_SECTIONS: Array<{
    id: SettingsSectionId;
    title: string;
    eyebrow: string;
    description: string;
    icon: string;
}> = [
    {
        id: 'general',
        title: 'Allgemein',
        eyebrow: 'Basis',
        description: 'Schnellerfassung von überall, Benachrichtigungen, Verhalten beim Schließen und Sicherungen.',
        icon: 'Settings',
    },
    {
        id: 'appearance',
        title: 'Darstellung',
        eyebrow: 'Oberfläche',
        description: 'Farbschema der App.',
        icon: 'Palette',
    },
    {id: 'agents', title: 'MCP', eyebrow: 'Agenten', description: 'Externen Agenten Zugriff auf NoteBases geben.', icon: 'Plug'},
    {
        id: 'imports',
        title: 'Import',
        eyebrow: 'Quellen',
        description: 'Inhalte aus anderen Systemen übernehmen.',
        icon: 'Download',
    },
    {
        id: 'layout',
        title: 'Layout',
        eyebrow: 'Arbeitsfläche',
        description: 'Sichtbarkeit und Aufbau der Hauptbereiche.',
        icon: 'PanelLeft',
    },
    {
        id: 'explorer',
        title: 'Explorer',
        eyebrow: 'Navigation',
        description: 'Dateien und Ordner in der NoteBase anzeigen.',
        icon: 'FolderTree',
    },
    {
        id: 'statusbar',
        title: 'Statusleiste',
        eyebrow: 'Feedback',
        description: 'Informationen am unteren Fensterrand steuern.',
        icon: 'PanelBottom',
    },
    {
        id: 'tasks',
        title: 'Tasks',
        eyebrow: 'Arbeitsmodus',
        description: 'Aufgabenfunktionen für deinen Workflow.',
        icon: 'ListChecks',
    }
];
export function SettingsEditorPanel({ initialSection = 'general', theme, backendUrl, vaultLoaded, sidebarOpen, explorerOptions, statusBarPrefs, taskFeatureSettings, settingsDirty, saving, saveError, suspended, onClose, setSidebarOpen, setExplorerOptions, setStatusBarPrefs, setTaskFeatureSettings, onThemeChange, onSave, onDiscard, onImportComplete, onShowImported, }: SettingsEditorPanelProps) {
    const [activeSectionId, setActiveSectionId] = useState<SettingsSectionId>(initialSection);
    const [importOperation, setImportOperation] = useState<ImportOperation>(null);
    // The ref blocks closing and double starts before React has rendered the new state.
    const importOperationRef = useRef<ImportOperation>(null);
    const changeImportOperation = (operation: ImportOperation) => {importOperationRef.current = operation; setImportOperation(operation);};
    const busy = saving || importOperation !== null;
    const root = useDialogFocus({active: !suspended, busy});
    const sectionBody = useRef<HTMLDivElement>(null);
    const close = () => {if (!saving && !importOperationRef.current && !suspended) onClose();};
    const selectSection = (sectionId: SettingsSectionId) => {
        if (busy) return;
        setActiveSectionId(sectionId);
        sectionBody.current?.scrollTo(0, 0);
    };
    const activeSection = useMemo(() => SETTINGS_SECTIONS.find((section) => section.id === activeSectionId) ?? SETTINGS_SECTIONS[0], [activeSectionId]);
    return createPortal(<div className={`modal-overlay settings-overlay${suspended ? ' is-suspended' : ''}`} role="presentation" inert={suspended || undefined} aria-hidden={suspended || undefined} onMouseDown={(event) => {
            if (event.target === event.currentTarget) {
                event.preventDefault();
                close();
            }
        }}>
      <div className="settings-modal" ref={root} role="dialog" aria-modal="true" aria-labelledby="settings-modal-title" aria-busy={busy || undefined} tabIndex={-1}
        onKeyDown={event => {
            event.stopPropagation();
            if (event.key === 'Escape') {event.preventDefault(); close(); return;}
            trapDialogTab(event);
        }}>
        <fieldset className="settings-controls" disabled={busy}>
        <aside className="settings-nav" aria-label="Einstellungsbereiche">
          <div className="settings-nav-heading">
            <span>Optionen</span>
            <strong id="settings-modal-title">Einstellungen</strong>
          </div>
          <nav aria-label="Einstellungsbereiche" onKeyDown={event => {
              if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || busy) return;
              const direction = ['ArrowDown','ArrowRight'].includes(event.key) ? 1 : ['ArrowUp','ArrowLeft'].includes(event.key) ? -1 : 0;
              if (!direction && event.key !== 'Home' && event.key !== 'End') return;
              event.preventDefault();
              const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button')];
              const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
              const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : (index + direction + buttons.length) % buttons.length;
              buttons[next]?.click(); buttons[next]?.focus();
          }}>
            {SETTINGS_SECTIONS.map((section) => (<button key={section.id} type="button" className={section.id === activeSectionId ? 'active' : ''}
              aria-current={section.id === activeSectionId ? 'page' : undefined} aria-controls="settings-section-panel" onClick={() => selectSection(section.id)}>
                <LucideNamedIcon name={section.icon} size={15}/>
                <span>{section.title}</span>
              </button>))}
          </nav>
        </aside>

        <main className="settings-content">
          <header className="settings-content-header">
            <div>
              <span>{activeSection.eyebrow}</span>
              <h3>{activeSection.title}</h3>
              <p>{activeSection.description}</p>
            </div>
            <button type="button" className="icon-button compact muted" onClick={close} data-tooltip="Einstellungen schließen" aria-label="Einstellungen schließen">
              <LucideNamedIcon name="X" size={16}/>
            </button>
          </header>

          <div className="settings-section-body" ref={sectionBody} id="settings-section-panel" role="region" aria-label={activeSection.title} tabIndex={0}>
            {vaultLoaded && activeSectionId === 'general' && <RecoveryPanel backendUrl={backendUrl} />}
            {activeSectionId === 'agents' && <AgentConnections key={backendUrl + String(vaultLoaded)} backendUrl={backendUrl} vaultLoaded={vaultLoaded} />}
            {activeSectionId === 'general' ? (<section className="settings-block">
                <section className="settings-group">
                  <h4>Desktop</h4>
                  <DesktopIntegration/>
                </section>
              </section>) : null}

            {activeSectionId === 'appearance' ? (<section className="settings-block">
                <div className="settings-row">
                  <div>
                    <label htmlFor="settings-theme">Farbschema</label>
                    <p className="muted-copy">Gilt für die gesamte App.</p>
                  </div>
                  <select id="settings-theme" value={theme} onChange={(event) => onThemeChange(event.target.value === 'dark' ? 'dark' : 'light')}>
                    <option value="light">Hell</option>
                    <option value="dark">Dunkel</option>
                  </select>
                </div>
              </section>) : null}



            <ImportPanel hidden={activeSectionId !== 'imports'} backendUrl={backendUrl} vaultLoaded={vaultLoaded}
              operation={importOperation} onOperationChange={changeImportOperation} isBlocked={() => saving || importOperationRef.current !== null}
              onImportComplete={onImportComplete} onShowImported={onShowImported}/>

            {activeSectionId === 'layout' ? (<section className="settings-block">
                <label className="settings-toggle-row" htmlFor="settings-sidebar-open">
                  <span>
                    <strong>Sidebar anzeigen</strong>
                    <small>Linken Arbeitsbereich beim Start sichtbar halten.</small>
                  </span>
                  <input id="settings-sidebar-open" type="checkbox" checked={sidebarOpen} onChange={(event) => setSidebarOpen(event.target.checked)}/>
                </label>
              </section>) : null}

            {activeSectionId === 'explorer' ? (<section className="settings-block">
                <label className="settings-toggle-row" htmlFor="settings-explorer-show-hidden">
                  <span>
                    <strong>Nicht-Markdown-Dateien anzeigen</strong>
                    <small>Auch Hilfsdateien und andere Dateitypen im Explorer einblenden.</small>
                  </span>
                  <input id="settings-explorer-show-hidden" type="checkbox" checked={explorerOptions.showHiddenFiles} onChange={(event) => setExplorerOptions((prev) => ({ ...prev, showHiddenFiles: event.target.checked }))}/>
                </label>
                <label className="settings-toggle-row" htmlFor="settings-explorer-folders-first">
                  <span>
                    <strong>Ordner zuerst anzeigen</strong>
                    <small>Ordner vor Notizen und Dateien sortieren.</small>
                  </span>
                  <input id="settings-explorer-folders-first" type="checkbox" checked={explorerOptions.foldersFirst} onChange={(event) => setExplorerOptions((prev) => ({ ...prev, foldersFirst: event.target.checked }))}/>
                </label>
                <label className="settings-toggle-row" htmlFor="settings-explorer-show-icons">
                  <span>
                    <strong>Dateisymbole anzeigen</strong>
                    <small>Icons für Dateitypen und Ordner sichtbar machen.</small>
                  </span>
                  <input id="settings-explorer-show-icons" type="checkbox" checked={explorerOptions.showIcons} onChange={(event) => setExplorerOptions((prev) => ({ ...prev, showIcons: event.target.checked }))}/>
                </label>
                <label className="settings-toggle-row" htmlFor="settings-explorer-compact">
                  <span>
                    <strong>Kompakte Zeilen</strong>
                    <small>Mehr Einträge auf gleicher Fläche anzeigen.</small>
                  </span>
                  <input id="settings-explorer-compact" type="checkbox" checked={explorerOptions.compactMode} onChange={(event) => setExplorerOptions((prev) => ({ ...prev, compactMode: event.target.checked }))}/>
                </label>
              </section>) : null}

            {activeSectionId === 'statusbar' ? (<section className="settings-block">
                <label className="settings-toggle-row" htmlFor="settings-status-notebase">
                  <span>
                    <strong>NoteBase-Name anzeigen</strong>
                    <small>Aktuelle NoteBase in der Statusleiste nennen.</small>
                  </span>
                  <input id="settings-status-notebase" type="checkbox" checked={statusBarPrefs.showNoteBaseName} onChange={(event) => setStatusBarPrefs((prev) => ({ ...prev, showNoteBaseName: event.target.checked }))}/>
                </label>
                <label className="settings-toggle-row" htmlFor="settings-status-open-tasks">
                  <span>
                    <strong>Offene Tasks anzeigen</strong>
                    <small>Anzahl offener Aufgaben dauerhaft sichtbar halten.</small>
                  </span>
                  <input id="settings-status-open-tasks" type="checkbox" checked={statusBarPrefs.showOpenTasks} onChange={(event) => setStatusBarPrefs((prev) => ({ ...prev, showOpenTasks: event.target.checked }))}/>
                </label>
                <label className="settings-toggle-row" htmlFor="settings-status-due-today">
                  <span>
                    <strong>Heute fällige Tasks anzeigen</strong>
                    <small>Fällige Arbeit für den heutigen Tag hervorheben.</small>
                  </span>
                  <input id="settings-status-due-today" type="checkbox" checked={statusBarPrefs.showDueToday} onChange={(event) => setStatusBarPrefs((prev) => ({ ...prev, showDueToday: event.target.checked }))}/>
                </label>
                <label className="settings-toggle-row" htmlFor="settings-status-total-notes">
                  <span>
                    <strong>Anzahl Notizen anzeigen</strong>
                    <small>Gesamtumfang der NoteBase in der Statusleiste zeigen.</small>
                  </span>
                  <input id="settings-status-total-notes" type="checkbox" checked={statusBarPrefs.showTotalNotes} onChange={(event) => setStatusBarPrefs((prev) => ({ ...prev, showTotalNotes: event.target.checked }))}/>
                </label>
                <label className="settings-toggle-row" htmlFor="settings-status-message">
                  <span>
                    <strong>Statusmeldung anzeigen</strong>
                    <small>Rückmeldungen wie Speichern oder Import unten anzeigen.</small>
                  </span>
                  <input id="settings-status-message" type="checkbox" checked={statusBarPrefs.showStateMessage} onChange={(event) => setStatusBarPrefs((prev) => ({ ...prev, showStateMessage: event.target.checked }))}/>
                </label>
              </section>) : null}

            {activeSectionId === 'tasks' ? (<section className="settings-block">
                <label className="settings-toggle-row" htmlFor="settings-task-advanced">
                  <span>
                    <strong>Detailliertes Task-Handling</strong>
                    <small>Blocker, „Warten auf“ und „Nächster Schritt“ bei Tasks verwenden.</small>
                  </span>
                  <input id="settings-task-advanced" type="checkbox" checked={taskFeatureSettings.advancedTaskHandling} onChange={(event) => setTaskFeatureSettings((prev) => ({ ...prev, advancedTaskHandling: event.target.checked }))}/>
                </label>
                <label className="settings-toggle-row" htmlFor="settings-task-time-management">
                  <span>
                    <strong>Zeitmanagement bei Tasks</strong>
                    <small>Aufwandsschätzungen für Aufgaben aktivieren.</small>
                  </span>
                  <input id="settings-task-time-management" type="checkbox" checked={taskFeatureSettings.taskTimeManagement} onChange={(event) => setTaskFeatureSettings((prev) => ({ ...prev, taskTimeManagement: event.target.checked }))}/>
                </label>
              </section>) : null}
          </div>

          <footer className="settings-modal-actions">
            <div className="settings-save-feedback">
              {saveError ? <p role="alert">{saveError}</p> : null}
              <span role="status">{saving ? 'Einstellungen werden gespeichert …' : importOperation === 'picker' ? 'Dateiauswahl ist geöffnet …' : importOperation === 'preview' ? 'Importvorschau wird geladen …' : importOperation === 'import' ? 'Import läuft. Bitte warten …' : settingsDirty
                ? 'Nicht gespeicherte Änderungen' : 'Alle Einstellungen gespeichert'}</span>
            </div>
            <div>
              <button onClick={() => {
                  onDiscard();
                  root.current?.querySelector<HTMLButtonElement>('.settings-nav button[aria-current="page"]')?.focus();
              }} disabled={!settingsDirty}>
                Verwerfen
              </button>
              <button className="primary" onClick={onSave} disabled={!settingsDirty}>
                Speichern
              </button>
            </div>
          </footer>
        </main>
        </fieldset>
      </div>
    </div>, document.body);
}
