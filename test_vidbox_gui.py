import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import vidbox_downloader as core
from vidbox_gui import DownloaderApp


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = DownloaderApp(self.root)
        self.media = core.parse_media('https://vidbox.wtf/tv/123', require_episode=False)
        self.catalog = core.EpisodeCatalog('Example show', self.media, {1: (1, 2, 3), 2: (1, 2)})
        self.app.url.set(self.media.url)
        if self.app.pending_load:
            self.root.after_cancel(self.app.pending_load)
            self.app.pending_load = None
        self.app.catalog = self.catalog
        self.app.picker.set_catalog(self.catalog)

    def tearDown(self):
        self.app.picker.close_popup()
        for callback in self.root.tk.call('after', 'info'):
            self.root.after_cancel(callback)
        self.root.destroy()

    def test_dropdown_season_checkboxes_and_partial_selection(self):
        picker = self.app.picker
        picker.open_popup()
        self.root.update_idletasks()
        self.assertEqual(len(picker.episode_vars), 5)
        picker.toggle_season(1, True)
        self.assertEqual(picker.selected, {(1, 1), (1, 2), (1, 3)})
        self.assertEqual(picker.season_vars[1].get(), 1)
        picker.toggle_episode((1, 2), False)
        self.assertEqual(picker.season_vars[1].get(), 2)
        picker.toggle_season(2, True)
        self.assertIn('4 episodes / 2 seasons', picker.caption.get())
        picker.close_popup()
        picker.open_popup()
        self.assertFalse(picker.episode_vars[(1, 2)].get())
        self.assertTrue(picker.episode_vars[(2, 1)].get())

    def test_select_all_and_clear(self):
        picker = self.app.picker
        picker.select_all()
        self.assertEqual(len(self.catalog.jobs(picker.selected)), 5)
        picker.clear()
        self.assertEqual(picker.selected, set())

    def test_selected_episodes_create_separate_queue_items(self):
        self.app.picker.selected = {(2, 2), (1, 3)}
        self.app.speed_limit.set('0.5')
        observed = []
        def run(jobs, *args, **kwargs):
            self.assertEqual(kwargs['rate_limit'], 524288)
            observed.extend(jobs)
            for index, _ in enumerate(jobs):
                kwargs['on_status'](index, 'Complete')
            return core.BatchResult([Path('episode1.mp4'), Path('episode2.mp4')], [])
        with patch('vidbox_gui.threading.Thread') as thread, patch.object(core, 'run_queue', side_effect=run):
            self.app.start()
            self.assertTrue(self.app.busy)
            self.assertEqual(len(self.app.queue.get_children()), 2)
            thread.call_args.kwargs['target']()
            self.app.poll()
        self.assertEqual([(job.season, job.episode) for job in observed], [(1, 3), (2, 2)])
        self.assertEqual([self.app.queue.set(row, 'status') for row in self.app.queue.get_children()], ['Complete', 'Complete'])
        self.assertFalse(self.app.busy)

    def test_empty_selection_does_not_start_download(self):
        with patch('vidbox_gui.threading.Thread') as thread, patch('vidbox_gui.messagebox.showerror') as error:
            self.app.start()
            thread.assert_not_called()
            self.assertIn('Choose at least one episode', error.call_args.args[1])

    def test_changing_url_discards_previous_show_selection(self):
        self.app.picker.select_all()
        self.app.url.set('https://vidbox.wtf/tv/456')
        self.assertIsNone(self.app.catalog)
        self.assertFalse(self.app.picker.selected)
        self.assertEqual(str(self.app.picker.button['state']), 'disabled')

    def test_log_is_bounded_and_processed_in_small_batches(self):
        for index in range(750):
            self.app.messages.put(f'Progress line {index}')
        self.app.poll()
        self.assertEqual(self.app.messages.qsize(), 650)
        for _ in range(7):
            self.app.poll()
        self.assertTrue(self.app.messages.empty())
        lines = int(self.app.output.index('end-1c').split('.')[0])
        self.assertLessEqual(lines, 600)
        contents = self.app.output.get('1.0', 'end')
        self.assertIn('Progress line 749', contents)
        self.assertNotIn('Progress line 0\n', contents)


if __name__ == '__main__':
    unittest.main()
