import { InstallationService } from "../../../shared/installation/installation.service";
import {
  Component,
  computed,
  HostListener,
  inject,
  input,
  OnDestroy,
  OnInit,
  signal,
} from "@angular/core";
import { takeUntilDestroyed, toSignal } from "@angular/core/rxjs-interop";
import { Actions, ofType } from "@ngrx/effects";
import { Store } from "@ngrx/store";
import { firstValueFrom } from "rxjs";

import { ActivatedRoute, RouterLink } from "@angular/router";
import { MatButtonModule } from "@angular/material/button";
import { MatCardModule } from "@angular/material/card";
import { MatIconModule } from "@angular/material/icon";
import { MatFormFieldModule } from "@angular/material/form-field";
import { MatInputModule } from "@angular/material/input";
import { FormsModule } from "@angular/forms";
import { A11yModule } from "@angular/cdk/a11y";
import { MonacoEditorModule, NGX_MONACO_EDITOR_CONFIG } from "ngx-monaco-editor-v2";
import type * as Monaco from "monaco-editor";

import { BASE_PATH, InstancesService } from "../../../api/generated/index";
import { type BrowserEntry } from "../../../state/instances-s3/instances-s3.reducer";
import {
  s3EditorClosed,
  s3EditorContentLoadFailed,
  s3EditorContentLoaded,
  s3EditorOpenRequested,
  s3EditorSaveRequested,
  s3EditorSaveFailed,
  s3EditorSaveSucceeded,
  s3FileUploadRequested,
  s3FolderTreeRemoved,
  s3NavigateTo,
  s3PageOpened,
} from "../../../state/instances-s3/instances-s3.actions";
import {
  selectS3PageError,
  selectS3PageLoading,
  selectS3BucketName,
  selectS3CurrentPath,
  selectS3EditorFileName,
  selectS3EditorFilePath,
  selectS3EditorLoading,
  selectS3EditorOpen,
  selectS3Entries,
  selectS3UploadFileName,
  selectS3UploadLoading,
  selectS3InstanceName,
  selectS3KnownFolderPaths,
  selectS3Prefix,
} from "../../../state/instances-s3/instances-s3.selectors";
import { displayFailure, displaySuccess } from "../../../state/shared/shared.actions";
import { AuthStore } from "../../../shared/auth/auth.store";
import { mapApiErrorMessage } from "../../../shared/api-error-message";

@Component({
  selector: "app-instance-s3-browser-page",
  standalone: true,
  imports: [
    RouterLink,
    MatButtonModule,
    MatCardModule,
    MatIconModule,
    MatFormFieldModule,
    MatInputModule,
    FormsModule,
    A11yModule,
    MonacoEditorModule,
  ],
  providers: [
    {
      provide: NGX_MONACO_EDITOR_CONFIG,
      useValue: {
        baseUrl: "assets",
      },
    },
  ],
  styleUrl: "./instance-s3-browser-page.component.scss",
  templateUrl: "./instance-s3-browser-page.component.html",
})
export class InstanceS3BrowserPageComponent implements OnInit, OnDestroy {
  readonly embedded = input(false);
  readonly installation = inject(InstallationService);
  private readonly store = inject(Store);
  private readonly apiBase = inject(BASE_PATH, { optional: true }) ?? "";
  private readonly instancesApi = inject(InstancesService);
  private readonly route = inject(ActivatedRoute);
  private readonly actions$ = inject(Actions);
  private readonly auth = inject(AuthStore);

  readonly instanceId = computed(() => this.route.snapshot.paramMap.get("id"));
  readonly hasValidId = computed(() => {
    const id = (this.instanceId() ?? "").trim();
    return !!id && /^[0-9]+$/.test(id);
  });

  // Store state
  readonly instanceName = toSignal(this.store.select(selectS3InstanceName), { initialValue: "" });
  readonly pageError = toSignal(this.store.select(selectS3PageError), { initialValue: "" });
  readonly pageLoading = toSignal(this.store.select(selectS3PageLoading), { initialValue: false });
  readonly bucketName = toSignal(this.store.select(selectS3BucketName), { initialValue: "" });
  readonly prefix = toSignal(this.store.select(selectS3Prefix), { initialValue: "" });
  readonly currentPath = toSignal(this.store.select(selectS3CurrentPath), { initialValue: "/" });
  readonly entries = toSignal(this.store.select(selectS3Entries), { initialValue: [] });
  readonly knownFolderPaths = toSignal(this.store.select(selectS3KnownFolderPaths), {
    initialValue: ["/"],
  });
  readonly editorOpen = toSignal(this.store.select(selectS3EditorOpen), { initialValue: false });
  readonly editorLoading = toSignal(this.store.select(selectS3EditorLoading), {
    initialValue: false,
  });
  readonly editorFileName = toSignal(this.store.select(selectS3EditorFileName), {
    initialValue: "",
  });
  readonly editorFilePath = toSignal(this.store.select(selectS3EditorFilePath), {
    initialValue: "",
  });
  readonly uploadLoading = toSignal(this.store.select(selectS3UploadLoading), {
    initialValue: false,
  });
  readonly uploadFileName = toSignal(this.store.select(selectS3UploadFileName), {
    initialValue: "",
  });
  readonly uploadBusy = computed(() => !!this.localUploadStatus() || this.uploadLoading());
  readonly canWriteInstances = computed(
    () => this.auth.canWriteInstances() && this.installation.allows("artifact_write"),
  );
  readonly prefixLabel = computed(() => this.prefix().trim() || "bucket root");
  readonly repositoryRootPath = computed(() => {
    const bucket = this.bucketName().trim();
    if (!bucket) {
      return "No S3 location configured";
    }
    const prefix = this.prefix().trim();
    return prefix ? `s3://${bucket}/${prefix}` : `s3://${bucket}`;
  });
  readonly uploadStatusLabel = computed(() => {
    if (this.localUploadStatus()) return this.localUploadStatus();
    if (this.uploadLoading()) {
      return `Uploading ${this.uploadFileName() || "file"}...`;
    }
    return "";
  });

  // Local UI state
  query = "";
  private readonly localUploadStatus = signal("");
  creatingFolder = false;
  newFolderName = "";
  editorContent = "";
  readonly original = signal<string | null>(null);
  readonly loadFailed = signal(false);
  readonly saving = signal(false);
  editorOptions = {
    theme: "vs-dark",
    language: "plaintext",
    readOnly: false,
    automaticLayout: true,
    minimap: { enabled: false },
  };
  private editorInstance: Monaco.editor.IStandaloneCodeEditor | null = null;
  private readonly knownFolderPathsSet = new Set<string>(["/"]);

  get filteredEntries() {
    const q = this.query.trim().toLowerCase();
    const currentPath = this.currentPath();
    return this.entries().filter((entry) => {
      if (entry.path !== currentPath) {
        return false;
      }
      if (!q) {
        return true;
      }
      return entry.name.toLowerCase().includes(q);
    });
  }

  get breadcrumbs() {
    const parts = this.currentPath().split("/").filter(Boolean);
    const crumbs = [{ label: "root", path: "/" }];
    let acc = "";
    for (const part of parts) {
      acc += `/${part}`;
      crumbs.push({ label: part, path: acc });
    }
    return crumbs;
  }

  get treeNodes() {
    return this.knownFolderPaths()
      .filter((path) => path !== "/")
      .sort()
      .map((path) => {
        const parts = path.split("/").filter(Boolean);
        return {
          label: parts[parts.length - 1],
          path,
          level: parts.length - 1,
        };
      });
  }

  constructor() {
    this.actions$
      .pipe(ofType(s3EditorContentLoaded), takeUntilDestroyed())
      .subscribe(({ content }) => {
        this.original.set(content);
        this.loadFailed.set(false);
        this.editorContent = content;
        this.editorInstance?.setValue(content);
      });

    this.actions$.pipe(ofType(s3EditorContentLoadFailed), takeUntilDestroyed()).subscribe(() => {
      this.original.set(null);
      this.loadFailed.set(true);
    });

    this.actions$.pipe(ofType(s3EditorSaveFailed), takeUntilDestroyed()).subscribe(() => {
      this.saving.set(false);
      this.editorInstance?.updateOptions({ readOnly: false });
    });

    this.actions$
      .pipe(ofType(s3EditorClosed, s3EditorSaveSucceeded), takeUntilDestroyed())
      .subscribe(() => {
        this.editorContent = "";
        this.original.set(null);
        this.loadFailed.set(false);
        this.saving.set(false);
        this.editorInstance = null;
      });
  }

  ngOnInit(): void {
    this.reload();
  }
  reload(): void {
    if (!this.hasValidId()) {
      return;
    }
    this.store.dispatch(s3PageOpened({ instanceId: (this.instanceId() ?? "").trim() }));
  }

  isActivePath(path: string): boolean {
    return this.currentPath() === path;
  }

  isEditableEntry(entry: BrowserEntry): boolean {
    if (!entry || entry.type !== "file") {
      return false;
    }
    const name = `${entry.name ?? ""}`.trim().toLowerCase();
    return name.endsWith(".py") || name.endsWith(".pbtxt");
  }

  openEntry(entry: BrowserEntry) {
    if (entry.type === "folder") {
      const nextPath = this.joinPath(this.currentPath(), entry.name);
      const instanceId = (this.instanceId() ?? "").trim();
      if (instanceId) {
        this.store.dispatch(s3NavigateTo({ instanceId, path: nextPath }));
      }
      return;
    }

    if (entry.type === "file" && this.canEditEntry(entry)) {
      this.startEdit(entry);
    }
  }

  startEdit(entry: BrowserEntry): void {
    if (entry.type !== "file" || !this.canEditEntry(entry)) {
      return;
    }
    const instanceId = (this.instanceId() ?? "").trim();
    if (!instanceId) {
      return;
    }
    const filePath = this.joinPath(this.currentPath(), entry.name);
    this.editorContent = "";
    this.editorOptions = {
      ...this.editorOptions,
      language: this.detectLanguage(entry.name),
    };
    this.store.dispatch(s3EditorOpenRequested({ instanceId, filePath, fileName: entry.name }));
  }

  retryLoad(): void {
    const instanceId = this.instanceId();
    if (!instanceId || !this.loadFailed() || !this.canWriteInstances()) return;
    this.loadFailed.set(false);
    this.store.dispatch(
      s3EditorOpenRequested({
        instanceId,
        fileName: this.editorFileName(),
        filePath: this.editorFilePath(),
      }),
    );
  }

  @HostListener("window:beforeunload", ["$event"])
  protectDraft(event: BeforeUnloadEvent): void {
    if (this.saving() || (this.original() !== null && this.editorContent !== this.original()))
      event.preventDefault();
  }

  canLeave(): boolean {
    if (this.saving()) return false;
    return (
      this.original() === null ||
      this.original() === this.editorContent ||
      window.confirm('Discard unsaved changes to "' + this.editorFileName() + '"?')
    );
  }

  ngOnDestroy(): void {
    if (this.editorOpen()) this.store.dispatch(s3EditorClosed());
  }

  closeEditor(): void {
    if (this.canLeave()) this.store.dispatch(s3EditorClosed());
  }

  saveAndCloseEditor(): void {
    if (this.original() === null || this.editorLoading() || this.saving()) return;
    const instanceId = (this.instanceId() ?? "").trim();
    const filePath = this.editorFilePath();
    if (!instanceId || !filePath || !this.canWriteInstances()) {
      return;
    }

    if (this.isConfigPbtxtFile(filePath)) {
      const syntaxError = this.getPbtxtSyntaxError();
      if (syntaxError) {
        this.store.dispatch(displayFailure({ title: "Syntax error", message: syntaxError }));
        return;
      }
    }

    this.saving.set(true);
    this.editorInstance?.updateOptions({ readOnly: true });
    this.store.dispatch(
      s3EditorSaveRequested({ instanceId, filePath, content: this.editorContent }),
    );
  }

  goTo(path: string): void {
    const instanceId = (this.instanceId() ?? "").trim();
    if (instanceId) {
      this.store.dispatch(s3NavigateTo({ instanceId, path }));
    }
  }

  goUp(): void {
    if (this.currentPath() === "/") {
      return;
    }
    const parts = this.currentPath().split("/").filter(Boolean);
    parts.pop();
    const nextPath = parts.length ? `/${parts.join("/")}` : "/";
    this.goTo(nextPath);
  }

  onUpload(event: Event): void {
    const input = event.target as HTMLInputElement | null;
    if (!input?.files?.length) {
      return;
    }
    if (!this.canWriteInstances() || this.uploadBusy()) {
      input.value = "";
      return;
    }
    const instanceId = (this.instanceId() ?? "").trim();
    if (!instanceId) {
      input.value = "";
      return;
    }

    const file = input.files[0];
    const filePath = this.joinPath(this.currentPath(), file.name);
    const currentPath = this.currentPath();
    this.localUploadStatus.set(`Reading ${file.name}...`);

    void file
      .arrayBuffer()
      .then((buffer) => {
        this.store.dispatch(
          s3FileUploadRequested({
            instanceId,
            filePath,
            content: buffer,
            contentType: file.type || "application/octet-stream",
            fileName: file.name,
            currentPath,
          }),
        );
      })
      .catch((error: unknown) => {
        const message =
          error instanceof Error && error.message
            ? error.message
            : `Failed to read file ${file.name}.`;
        this.store.dispatch(displayFailure({ title: "Upload failed", message }));
      })
      .finally(() => {
        this.localUploadStatus.set("");
        input.value = "";
      });
  }

  async onUploadFolder(event: Event): Promise<void> {
    const input = event.target as HTMLInputElement | null;
    const files = Array.from(input?.files ?? []);
    if (!files.length) {
      return;
    }
    if (!this.canWriteInstances() || this.uploadBusy()) {
      if (input) {
        input.value = "";
      }
      return;
    }
    const instanceId = (this.instanceId() ?? "").trim();
    if (!instanceId) {
      if (input) {
        input.value = "";
      }
      return;
    }

    const currentPath = this.currentPath();
    this.localUploadStatus.set(`Uploading 0/${files.length} files...`);

    const failed: string[] = [];
    for (const [index, file] of files.entries()) {
      const relativePath = this.getUploadRelativePath(file);
      const filePath = this.joinPath(currentPath, relativePath);
      try {
        const buffer = await file.arrayBuffer();
        await firstValueFrom(
          this.instancesApi.putInstanceS3ContentApiInstancesInstanceIdS3ContentPut(
            buffer,
            filePath,
            instanceId,
            file.type || "application/octet-stream",
          ),
        );
      } catch {
        failed.push(relativePath);
      } finally {
        this.localUploadStatus.set(`Uploading ${index + 1}/${files.length} files...`);
      }
    }

    this.localUploadStatus.set("");
    if (input) {
      input.value = "";
    }
    this.store.dispatch(s3NavigateTo({ instanceId, path: currentPath }));

    if (failed.length) {
      const shown = failed.slice(0, 3).join(", ");
      const suffix = failed.length > 3 ? ` and ${failed.length - 3} more` : "";
      this.store.dispatch(
        displayFailure({
          title: "Folder upload incomplete",
          message: `Uploaded ${files.length - failed.length}/${files.length} files. Failed: ${shown}${suffix}.`,
        }),
      );
      return;
    }

    this.store.dispatch(displaySuccess({ message: `Uploaded folder with ${files.length} files.` }));
  }

  startCreateFolder(): void {
    if (!this.canWriteInstances() || this.uploadBusy()) {
      return;
    }
    this.creatingFolder = true;
    this.newFolderName = "";
  }

  cancelCreateFolder(): void {
    this.creatingFolder = false;
    this.newFolderName = "";
  }

  async createFolder(): Promise<void> {
    const folderName = this.newFolderName.trim();
    const validationError = this.getFolderNameError(folderName);
    if (validationError) {
      this.store.dispatch(
        displayFailure({ title: "Create folder failed", message: validationError }),
      );
      return;
    }

    const instanceId = (this.instanceId() ?? "").trim();
    if (!instanceId || !this.canWriteInstances()) {
      return;
    }

    const currentPath = this.currentPath();
    const folderPath = this.joinFolderMarkerPath(currentPath, folderName);
    try {
      await firstValueFrom(
        this.instancesApi.putInstanceS3ContentApiInstancesInstanceIdS3ContentPut(
          new Uint8Array([0]).buffer,
          folderPath,
          instanceId,
          "application/x-directory",
        ),
      );
      this.creatingFolder = false;
      this.newFolderName = "";
      this.store.dispatch(displaySuccess({ message: `Created folder ${folderName}.` }));
      this.store.dispatch(s3NavigateTo({ instanceId, path: currentPath }));
    } catch (error) {
      this.store.dispatch(
        displayFailure({
          title: "Create folder failed",
          message: mapApiErrorMessage(error, `Failed to create folder ${folderName}.`),
        }),
      );
    }
  }

  canEditEntry(entry: BrowserEntry): boolean {
    return this.canWriteInstances() && this.isEditableEntry(entry);
  }

  private isConfigPbtxtFile(filePath: string): boolean {
    return filePath.trim().toLowerCase().endsWith("/config.pbtxt");
  }

  onEditorInit(editor: Monaco.editor.IStandaloneCodeEditor): void {
    this.editorInstance = editor;
    if (typeof this.editorContent === "string" && this.editorInstance?.setValue) {
      this.editorInstance.setValue(this.editorContent);
    }
  }

  private getMonacoSyntaxError(): string | null {
    const monacoApi = (globalThis as typeof globalThis & { monaco?: typeof Monaco })?.monaco;
    const model = this.editorInstance?.getModel?.();

    if (!monacoApi?.editor || !model) {
      return null;
    }

    const markers = monacoApi.editor.getModelMarkers({ resource: model.uri }) ?? [];
    const errorSeverity = monacoApi.MarkerSeverity?.Error ?? 8;
    const firstError = markers.find(
      (marker: Monaco.editor.IMarker) => marker?.severity === errorSeverity,
    );

    if (!firstError) {
      return null;
    }

    const line = firstError.startLineNumber;
    const column = firstError.startColumn;
    const message = `${firstError.message ?? ""}`.trim();

    if (message) {
      return `Syntaxfehler in config.pbtxt (Zeile ${line}, Spalte ${column}): ${message}`;
    }

    return `Syntaxfehler in config.pbtxt (Zeile ${line}, Spalte ${column}). Bitte rote Marker korrigieren.`;
  }

  private getPbtxtSyntaxError(): string | null {
    const monacoError = this.getMonacoSyntaxError();
    if (monacoError) {
      return monacoError;
    }
    return this.getBracketFallbackError(this.editorContent);
  }

  private getBracketFallbackError(text: string): string | null {
    const stack: Array<{ char: "{" | "[" | "("; line: number; col: number }> = [];
    const matching: Record<string, "{" | "[" | "("> = {
      "}": "{",
      "]": "[",
      ")": "(",
    };
    const expectedCloser: Record<"{" | "[" | "(", string> = {
      "{": "}",
      "[": "]",
      "(": ")",
    };

    let line = 1;
    let col = 0;
    let inString = false;
    let quoteChar = "";
    let escaped = false;

    for (let index = 0; index < text.length; index++) {
      const char = text[index];

      if (char === "\n") {
        line += 1;
        col = 0;
      } else {
        col += 1;
      }

      if (inString) {
        if (escaped) {
          escaped = false;
          continue;
        }
        if (char === "\\") {
          escaped = true;
          continue;
        }
        if (char === quoteChar) {
          inString = false;
          quoteChar = "";
        }
        continue;
      }

      if (char === "#") {
        while (index + 1 < text.length && text[index + 1] !== "\n") {
          index += 1;
        }
        continue;
      }

      if (char === '"' || char === "'") {
        inString = true;
        quoteChar = char;
        continue;
      }

      if (char === "{" || char === "[" || char === "(") {
        stack.push({ char: char as "{" | "[" | "(", line, col });
        continue;
      }

      if (char in matching) {
        const top = stack.pop();
        if (!top) {
          return `Syntaxfehler in config.pbtxt (Zeile ${line}, Spalte ${col}): Unerwartetes '${char}'.`;
        }
        if (top.char !== matching[char]) {
          return `Syntaxfehler in config.pbtxt (Zeile ${line}, Spalte ${col}): Erwartet '${expectedCloser[top.char]}', gefunden '${char}'.`;
        }
      }
    }

    if (inString) {
      return "Syntaxfehler in config.pbtxt: Nicht geschlossene Zeichenkette.";
    }

    const unclosed = stack.pop();
    if (unclosed) {
      return `Syntaxfehler in config.pbtxt (Zeile ${unclosed.line}, Spalte ${unclosed.col}): Fehlendes '${expectedCloser[unclosed.char]}'.`;
    }

    return null;
  }

  downloadUrl(entry: BrowserEntry): string {
    const path = this.joinPath(this.currentPath(), entry.name);
    const query = new URLSearchParams({ path });
    return `${this.apiBase.replace(/\/$/, "")}/api/instances/${this.instanceId()}/s3/content/raw?${query}`;
  }

  async deleteEntry(entry: BrowserEntry): Promise<void> {
    if (!this.canWriteInstances()) {
      return;
    }
    const instanceId = (this.instanceId() ?? "").trim();
    if (!instanceId) {
      return;
    }

    const entryPath =
      entry.type === "folder"
        ? this.joinFolderMarkerPath(this.currentPath(), entry.name)
        : this.joinPath(this.currentPath(), entry.name);
    const targetLabel =
      entry.type === "folder" ? `folder ${entry.name} and all child files` : `file ${entry.name}`;
    const confirmed = window.confirm(`Delete ${targetLabel}?`);
    if (!confirmed) {
      return;
    }

    try {
      await firstValueFrom(
        this.instancesApi.deleteInstanceS3ContentApiInstancesInstanceIdS3ContentDelete(
          instanceId,
          entryPath,
        ),
      );
      if (entry.type === "folder") {
        this.store.dispatch(s3FolderTreeRemoved({ path: entryPath }));
      }
      this.store.dispatch(displaySuccess({ message: `Deleted ${entry.name}.` }));
      this.store.dispatch(s3NavigateTo({ instanceId, path: this.currentPath() }));
    } catch (error) {
      this.store.dispatch(
        displayFailure({
          title: "Delete failed",
          message: mapApiErrorMessage(error, `Failed to delete ${entry.name}.`),
        }),
      );
    }
  }

  private detectLanguage(fileName: string): string {
    const ext = fileName.split(".").pop()?.toLowerCase() ?? "";
    const byExt: Record<string, string> = { py: "python", pbtxt: "plaintext" };
    return byExt[ext] ?? "plaintext";
  }

  private joinPath(basePath: string, name: string): string {
    const base = this.normalizePath(basePath);
    const cleanName = `${name ?? ""}`.replace(/^\/+|\/+$/g, "");
    if (!cleanName) {
      return base;
    }
    return this.normalizePath(`${base}/${cleanName}`);
  }

  private normalizePath(path: string | null | undefined): string {
    const clean = `${path ?? ""}`.replace(/\/+/g, "/").replace(/^\/+|\/+$/g, "");
    return clean ? `/${clean}` : "/";
  }

  private joinFolderMarkerPath(basePath: string, folderName: string): string {
    return `${this.joinPath(basePath, folderName)}/`;
  }

  private getFolderNameError(folderName: string): string {
    if (!folderName) {
      return "Folder name is required.";
    }
    if (folderName === "." || folderName === "..") {
      return "Folder name must not be '.' or '..'.";
    }
    if (/[\\/]/.test(folderName)) {
      return "Folder name must not contain slashes.";
    }
    const duplicate = this.entries().some(
      (entry) =>
        entry.path === this.currentPath() &&
        entry.type === "folder" &&
        entry.name.toLowerCase() === folderName.toLowerCase(),
    );
    if (duplicate) {
      return `Folder ${folderName} already exists.`;
    }
    return "";
  }

  private getUploadRelativePath(file: File): string {
    const withRelativePath = file as File & { webkitRelativePath?: string };
    return `${withRelativePath.webkitRelativePath || file.name}`.replace(/\\/g, "/");
  }
}
