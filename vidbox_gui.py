"""Desktop interface and the season/episode checkbox dropdown."""
from pathlib import Path
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import vidbox_downloader as core

LOG_LINE_LIMIT = 600


class EpisodePicker(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.catalog = None
        self.selected = set()
        self.popup = None
        self.season_vars = {}
        self.episode_vars = {}
        self.outside_binding = None
        self.caption = tk.StringVar(value='Choose episodes \u25be')
        self.button = ttk.Button(self, textvariable=self.caption, command=self.open_popup, state='disabled')
        self.button.pack(fill='x')

    def set_catalog(self, catalog, preselect=()):
        self.close_popup()
        self.catalog = catalog
        allowed = {(s, e) for s, episodes in catalog.episodes.items() for e in episodes} if catalog else set()
        self.selected = set(preselect) & allowed
        self.button.configure(state='normal' if catalog else 'disabled')
        self.sync()

    def set_enabled(self, enabled):
        if not enabled:
            self.close_popup()
        self.button.configure(state='normal' if enabled and self.catalog else 'disabled')

    def toggle_season(self, season, selected):
        choices = {(season, e) for e in self.catalog.episodes[season]}
        if selected:
            self.selected.update(choices)
        else:
            self.selected.difference_update(choices)
        self.sync()

    def toggle_episode(self, key, selected):
        if selected:
            self.selected.add(key)
        else:
            self.selected.discard(key)
        self.sync()

    def select_all(self):
        self.selected = {(s, e) for s, episodes in self.catalog.episodes.items() for e in episodes}
        self.sync()

    def clear(self):
        self.selected.clear()
        self.sync()

    def sync(self):
        count = len(self.selected)
        seasons = len({s for s, _ in self.selected})
        self.caption.set(f'{count} episodes / {seasons} seasons \u25be' if count else 'Choose episodes \u25be')
        for season, variable in self.season_vars.items():
            total = len(self.catalog.episodes[season])
            checked = sum((season, e) in self.selected for e in self.catalog.episodes[season])
            variable.set(1 if checked == total else 2 if checked else 0)
        for key, variable in self.episode_vars.items():
            variable.set(key in self.selected)
        if self.popup:
            self.count_caption.set(f'{count} episodes selected')

    def open_popup(self):
        if not self.catalog:
            return
        if self.popup:
            self.close_popup()
            return
        popup = self.popup = tk.Toplevel(self)
        popup.overrideredirect(True)
        popup.transient(self.winfo_toplevel())
        popup.configure(relief='solid', borderwidth=1)
        width = 370
        height = min(470, 115 + sum(len(e) + 1 for e in self.catalog.episodes.values()) * 27)
        x = min(self.winfo_rootx(), max(0, self.winfo_screenwidth() - width - 10))
        y = self.winfo_rooty() + self.winfo_height()
        if y + height > self.winfo_screenheight() - 40:
            y = max(0, self.winfo_rooty() - height)
        popup.geometry(f'{width}x{height}+{x}+{y}')
        popup.columnconfigure(0, weight=1)
        popup.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(popup, padding=8)
        toolbar.grid(row=0, column=0, sticky='ew')
        ttk.Button(toolbar, text='Select all', command=self.select_all).pack(side='left')
        ttk.Button(toolbar, text='Clear', command=self.clear).pack(side='left', padx=6)
        holder = ttk.Frame(popup)
        holder.grid(row=1, column=0, sticky='nsew')
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        canvas = tk.Canvas(holder, highlightthickness=0)
        canvas.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(holder, orient='vertical', command=canvas.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        canvas.configure(yscrollcommand=scrollbar.set)
        contents = ttk.Frame(canvas, padding=(8, 0, 8, 8))
        item = canvas.create_window((0, 0), window=contents, anchor='nw')
        contents.bind('<Configure>', lambda event: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda event: canvas.itemconfigure(item, width=event.width))
        popup.bind('<MouseWheel>', lambda event: canvas.yview_scroll(-int(event.delta / 120), 'units'))
        self.season_vars = {}
        self.episode_vars = {}
        for season, episodes in self.catalog.episodes.items():
            variable = tk.IntVar(value=0)
            self.season_vars[season] = variable
            label = 'Specials' if season == 0 else f'Season {season}'
            check = tk.Checkbutton(contents, text=f'{label} ({len(episodes)} episodes)', variable=variable,
                                   onvalue=1, offvalue=0, tristatevalue=2, anchor='w', font=('Segoe UI', 10, 'bold'),
                                   command=lambda s=season, v=variable: self.toggle_season(s, v.get() == 1))
            check.pack(fill='x', pady=(8, 2))
            for episode in episodes:
                key = (season, episode)
                variable = tk.BooleanVar(value=key in self.selected)
                self.episode_vars[key] = variable
                ttk.Checkbutton(contents, text=f'Episode {episode:02d}  (S{season:02d}E{episode:02d})',
                                variable=variable,
                                command=lambda k=key, v=variable: self.toggle_episode(k, v.get())).pack(fill='x', padx=(24, 0), pady=2)
        footer = ttk.Frame(popup, padding=8)
        footer.grid(row=2, column=0, sticky='ew')
        self.count_caption = tk.StringVar()
        ttk.Label(footer, textvariable=self.count_caption).pack(side='left')
        ttk.Button(footer, text='Done', command=self.close_popup).pack(side='right')
        popup.bind('<Escape>', lambda event: self.close_popup())

        def outside(event):
            if self.popup and not (popup.winfo_rootx() <= event.x_root <= popup.winfo_rootx() + popup.winfo_width()
                                   and popup.winfo_rooty() <= event.y_root <= popup.winfo_rooty() + popup.winfo_height()):
                if event.widget != self.button:
                    self.close_popup()

        self.outside_binding = self.winfo_toplevel().bind('<ButtonPress-1>', outside, add='+')
        self.sync()
        popup.update_idletasks()
        popup.lift()
        popup.focus_set()

    def close_popup(self):
        if self.outside_binding:
            self.winfo_toplevel().unbind('<ButtonPress-1>', self.outside_binding)
            self.outside_binding = None
        if self.popup:
            self.popup.destroy()
            self.popup = None
        self.season_vars = {}
        self.episode_vars = {}


class DownloaderApp:
    def __init__(self, window):
        self.window = window
        self.busy = False
        self.cancel = threading.Event()
        self.messages = queue.Queue()
        self.catalog = None
        self.pending_load = None
        window.title('Vidbox Downloader')
        window.geometry(f'900x{min(800, max(650, window.winfo_screenheight() - 100))}')
        window.minsize(760, 650)
        window.option_add('*Font', ('Segoe UI', 10))
        frame = ttk.Frame(window, padding=20)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(8, weight=1)
        frame.rowconfigure(10, weight=2)
        ttk.Label(frame, text='Vidbox Downloader', font=('Segoe UI', 20, 'bold')).grid(row=0, column=0, sticky='w')
        ttk.Label(frame, text='Download a movie or select multiple TV seasons and episodes.').grid(row=1, column=0, sticky='w', pady=(4, 18))
        ttk.Label(frame, text='Vidbox URL').grid(row=2, column=0, sticky='w')
        url_row = ttk.Frame(frame)
        url_row.grid(row=3, column=0, sticky='ew', pady=(4, 12))
        url_row.columnconfigure(0, weight=1)
        self.url = tk.StringVar()
        self.entry = ttk.Entry(url_row, textvariable=self.url)
        self.entry.grid(row=0, column=0, sticky='ew')
        self.load_button = ttk.Button(url_row, text='Load episodes', command=self.load_catalog)
        self.load_button.grid(row=0, column=1, padx=(8, 0))
        options_holder = ttk.Frame(frame)
        options_holder.grid(row=4, column=0, sticky='ew')
        options = ttk.Frame(options_holder)
        options.pack(fill='x')
        ttk.Label(options, text='Quality').pack(side='left')
        self.quality = tk.StringVar(value='best')
        self.quality_box = ttk.Combobox(options, textvariable=self.quality, values=['best', '1080', '720', '480', '360'], state='readonly', width=7)
        self.quality_box.pack(side='left', padx=(8, 20))
        ttk.Label(options, text='Retry limit').pack(side='left')
        self.retries = tk.StringVar(value='5')
        self.retry_box = ttk.Spinbox(options, from_=0, to=20, textvariable=self.retries, width=4)
        self.retry_box.pack(side='left', padx=(8, 20))
        self.picker = EpisodePicker(options)
        self.picker.pack(side='left', fill='x', expand=True)
        resources = ttk.Frame(options_holder)
        resources.pack(fill='x', pady=(8, 0))
        ttk.Label(resources, text='Speed limit').pack(side='left')
        self.speed_limit = tk.StringVar(value='1')
        self.speed_box = ttk.Combobox(resources, textvariable=self.speed_limit,
                                     values=['0.5', '1', '2', '5', 'Unlimited'], state='readonly', width=10)
        self.speed_box.pack(side='left', padx=(8, 6))
        ttk.Label(resources, text='MB/s   \u00b7   Runs in the background to keep your PC responsive').pack(side='left')
        self.episode_info = tk.StringVar(value='TV episodes load automatically after you paste a show URL.')
        ttk.Label(frame, textvariable=self.episode_info, wraplength=820).grid(row=5, column=0, sticky='w', pady=(8, 4))
        paths = ttk.Frame(frame)
        paths.grid(row=6, column=0, sticky='ew', pady=12)
        paths.columnconfigure(0, weight=1)
        self.folder = tk.StringVar(value=str(core.ROOT / 'downloads'))
        self.folder_entry = ttk.Entry(paths, textvariable=self.folder)
        self.folder_entry.grid(row=0, column=0, sticky='ew')
        self.folder_button = ttk.Button(paths, text='Choose folder', command=self.browse)
        self.folder_button.grid(row=0, column=1, padx=(8, 0))
        actions = ttk.Frame(frame)
        actions.grid(row=7, column=0, sticky='ew', pady=(0, 10))
        self.download_button = ttk.Button(actions, text='Download selection', command=self.start)
        self.download_button.pack(side='left')
        self.stop_button = ttk.Button(actions, text='Stop', state='disabled', command=self.stop)
        self.stop_button.pack(side='left', padx=8)
        ttk.Button(actions, text='Open folder', command=self.open_folder).pack(side='right')
        queue_frame = ttk.Frame(frame)
        queue_frame.grid(row=8, column=0, sticky='nsew')
        queue_frame.columnconfigure(0, weight=1)
        queue_frame.rowconfigure(0, weight=1)
        self.queue = ttk.Treeview(queue_frame, columns=('file', 'status'), show='headings', height=5, selectmode='none')
        self.queue.heading('file', text='Download queue')
        self.queue.heading('status', text='Status')
        self.queue.column('file', width=550)
        self.queue.column('status', width=130, stretch=False)
        self.queue.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(queue_frame, orient='vertical', command=self.queue.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.queue.configure(yscrollcommand=scrollbar.set)
        self.status = tk.StringVar(value='Ready')
        ttk.Label(frame, textvariable=self.status, wraplength=820).grid(row=9, column=0, sticky='w', pady=(12, 4))
        self.output = ScrolledText(frame, height=10, wrap='word', state='disabled', font=('Consolas', 9))
        self.output.grid(row=10, column=0, sticky='nsew')
        self.url.trace_add('write', self.url_changed)
        window.protocol('WM_DELETE_WINDOW', self.close)
        self.entry.focus_set()
        window.after(150, self.poll)

    def url_changed(self, *_):
        if self.pending_load:
            self.window.after_cancel(self.pending_load)
            self.pending_load = None
        if self.busy:
            return
        self.catalog = None
        self.picker.set_catalog(None)
        self.episode_info.set('TV episodes load automatically after you paste a show URL.')
        try:
            media = core.parse_media(self.url.get(), require_episode=False)
        except core.ToolError:
            return
        if media.kind == 'tv':
            self.pending_load = self.window.after(700, self.load_catalog)
        else:
            self.episode_info.set('Movie selected. Choose a folder and click Download selection.')

    def set_busy(self, busy):
        self.busy = busy
        for widget in (self.entry, self.load_button, self.download_button, self.retry_box, self.folder_entry, self.folder_button):
            widget.configure(state='disabled' if busy else 'normal')
        self.quality_box.configure(state='disabled' if busy else 'readonly')
        self.speed_box.configure(state='disabled' if busy else 'readonly')
        self.stop_button.configure(state='normal' if busy else 'disabled')
        self.picker.set_enabled(not busy)

    def load_catalog(self):
        self.pending_load = None
        if self.busy:
            return
        try:
            media = core.parse_media(self.url.get(), require_episode=False)
            if media.kind != 'tv':
                raise core.ToolError('Paste a TV show URL to load seasons and episodes.')
        except core.ToolError as error:
            messagebox.showerror('Check the URL', str(error), parent=self.window)
            return
        self.cancel.clear()
        self.set_busy(True)
        self.status.set('Loading seasons and episodes...')

        def worker():
            try:
                catalog = core.Resolver(self.messages.put, self.cancel).catalog(media)
            except Exception as error:
                core.close_native_http()
                self.messages.put(('error', core.redact(error)))
            else:
                core.close_native_http()
                self.messages.put(('catalog', catalog))
        threading.Thread(target=worker, daemon=True).start()

    def start(self):
        if self.busy:
            return
        try:
            media = core.parse_media(self.url.get(), require_episode=False)
            if media.kind == 'tv':
                if not self.catalog or self.catalog.media.id != media.id:
                    raise core.ToolError('Load the available episodes, then choose them in the checkbox dropdown.')
                jobs = self.catalog.jobs(self.picker.selected)
            else:
                jobs = [media]
            retries = int(self.retries.get())
            rate_limit = core.parse_speed_limit(self.speed_limit.get())
            if not 0 <= retries <= 20:
                raise ValueError()
            if not self.folder.get().strip():
                raise core.ToolError('Choose a download folder.')
        except ValueError:
            messagebox.showerror('Retry limit', 'Choose a retry limit from 0 to 20.', parent=self.window)
            return
        except core.ToolError as error:
            messagebox.showerror('Check your selection', str(error), parent=self.window)
            return
        if self.pending_load:
            self.window.after_cancel(self.pending_load)
            self.pending_load = None
        self.queue.delete(*self.queue.get_children())
        for index, job in enumerate(jobs):
            title = f'{self.catalog.title} S{job.season:02d}E{job.episode:02d}' if job.kind == 'tv' else f'Movie {job.id}'
            self.queue.insert('', 'end', iid=str(index), values=(title, 'Waiting'))
        self.cancel.clear()
        self.set_busy(True)
        self.status.set(f'Starting {len(jobs)} downloads...')
        destination, quality = self.folder.get(), self.quality.get()

        def worker():
            try:
                result = core.run_queue(jobs, destination, quality, self.messages.put, self.cancel, retries=retries,
                                        on_status=lambda index, status: self.messages.put(('job', index, status)),
                                        rate_limit=rate_limit)
                self.messages.put(('done', f'Queue finished: {len(result.completed)} complete, {len(result.failed)} failed.'))
            except core.Cancelled as error:
                self.messages.put(('done', str(error)))
            except Exception as error:
                self.messages.put(('error', core.redact(error)))
        threading.Thread(target=worker, daemon=True).start()

    def stop(self):
        self.cancel.set()
        self.status.set('Stopping after the current network request...')
        self.stop_button.configure(state='disabled')

    def browse(self):
        selected = filedialog.askdirectory(initialdir=self.folder.get() if Path(self.folder.get()).is_dir() else core.ROOT)
        if selected:
            self.folder.set(selected)

    def open_folder(self):
        try:
            path = Path(self.folder.get()).expanduser().resolve()
            path.mkdir(parents=True, exist_ok=True)
            if os.name == 'nt':
                os.startfile(path)
        except OSError as error:
            messagebox.showerror('Could not open folder', str(error), parent=self.window)

    def poll(self):
        lines = []
        try:
            for _ in range(100):
                message = self.messages.get_nowait()
                if isinstance(message, tuple):
                    kind = message[0]
                    if kind == 'job':
                        _, index, status = message
                        self.queue.set(str(index), 'status', status)
                        self.queue.see(str(index))
                        continue
                    _, message = message
                    if kind == 'catalog':
                        self.catalog = message
                        preselect = [(message.media.season, message.media.episode)] if message.media.episode is not None else []
                        self.picker.set_catalog(message, preselect)
                        count = sum(map(len, message.episodes.values()))
                        message = f'{message.title}: {len(message.episodes)} seasons, {count} episodes available. Choose episodes above.'
                        self.episode_info.set(message)
                    self.set_busy(False)
                    if kind == 'error':
                        for row in self.queue.get_children():
                            current = self.queue.set(row, 'status')
                            if current in ('Waiting', 'Downloading', 'Retrying'):
                                self.queue.set(row, 'status', 'Cancelled' if current == 'Waiting' else 'Failed')
                    if self.cancel.is_set():
                        for row in self.queue.get_children():
                            current = self.queue.set(row, 'status')
                            if current in ('Waiting', 'Downloading', 'Retrying'):
                                self.queue.set(row, 'status', 'Cancelled' if current == 'Waiting' else 'Stopped')
                self.status.set(message)
                lines.append(message)
        except queue.Empty:
            pass
        if lines:
            self.output.configure(state='normal')
            self.output.insert('end', '\n'.join(lines) + '\n')
            excess = int(self.output.index('end-1c').split('.')[0]) - LOG_LINE_LIMIT
            if excess > 0:
                self.output.delete('1.0', f'{excess + 1}.0')
            self.output.see('end')
            self.output.configure(state='disabled')
        self.window.after(250 if self.busy else 500, self.poll)

    def close(self):
        if self.busy:
            if not messagebox.askyesno('Stop downloads?', 'Stop the active download and cancel the remaining queue?', parent=self.window):
                return
            self.stop()
            def close_when_idle():
                if self.busy:
                    self.window.after(150, close_when_idle)
                else:
                    self.picker.close_popup()
                    self.window.destroy()
            close_when_idle()
        else:
            self.picker.close_popup()
            self.window.destroy()


def launch():
    window = tk.Tk()
    DownloaderApp(window)
    window.mainloop()
