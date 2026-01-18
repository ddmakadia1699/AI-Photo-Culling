"""
AI Photo Culling - PyQt6 GUI
Modern desktop application for photo culling with AWS Rekognition.
"""

import sys
import os
from pathlib import Path
from datetime import datetime
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QFileDialog, QProgressBar, QTableWidget,
    QTableWidgetItem, QHeaderView, QSplitter, QTextEdit, QGroupBox,
    QSpinBox, QDoubleSpinBox, QCheckBox, QTabWidget, QFrame,
    QMessageBox, QStatusBar, QToolBar, QStyle
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize
from PyQt6.QtGui import QPixmap, QFont, QColor, QIcon, QAction, QPalette

# Import core culling functions
from cull import (
    CONFIG, analyze_image, group_duplicates, generate_all_xmp_sidecars,
    generate_excel_report, is_raw_file, RAW_SUPPORT, organize_photos_by_rating
)


class AnalysisWorker(QThread):
    """Background worker for photo analysis."""
    progress = pyqtSignal(int, int, str)  # current, total, message
    image_done = pyqtSignal(dict)  # single image result
    finished = pyqtSignal(list, dict, float)  # results, stats, time
    error = pyqtSignal(str)

    def __init__(self, folder_path, config):
        super().__init__()
        self.folder_path = folder_path
        self.config = config
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        import time
        try:
            folder = Path(self.folder_path)
            all_ext = self.config['supported_extensions'] | self.config['raw_extensions']
            image_files = [f for f in folder.iterdir() if f.suffix.lower() in all_ext]

            if not image_files:
                self.error.emit("No images found in folder")
                return

            results = []
            stats = {
                'sharp_count': 0, 'blurry_count': 0, 'error_count': 0,
                'blink_count': 0, 'open_count': 0, 'no_face_count': 0,
                'duplicate_groups': 0, 'duplicates_found': 0,
                'unique_count': 0, 'no_exif_count': 0,
                'raw_count': len([f for f in image_files if f.suffix.lower() in self.config['raw_extensions']]),
                'regular_count': len([f for f in image_files if f.suffix.lower() in self.config['supported_extensions']])
            }

            start_time = time.time()

            for i, img_path in enumerate(sorted(image_files)):
                if self._is_cancelled:
                    break

                self.progress.emit(i + 1, len(image_files), f"Analyzing: {img_path.name}")
                result = analyze_image(str(img_path), debug=False)
                results.append(result)
                self.image_done.emit(result)

                # Update stats
                if result['blur_status'] == 'SHARP': stats['sharp_count'] += 1
                elif result['blur_status'] == 'BLURRY': stats['blurry_count'] += 1
                else: stats['error_count'] += 1

                if result['eye_status'] == 'OPEN': stats['open_count'] += 1
                elif result['eye_status'] == 'BLINK': stats['blink_count'] += 1
                elif result['eye_status'] == 'NO FACE': stats['no_face_count'] += 1

            if not self._is_cancelled:
                # Phase 2: Duplicate grouping
                self.progress.emit(len(image_files), len(image_files), "Grouping duplicates...")
                results = group_duplicates(results)

                for r in results:
                    if r['duplicate_status'] == 'KEEP': stats['duplicate_groups'] += 1
                    elif r['duplicate_status'] == 'DUPLICATE': stats['duplicates_found'] += 1
                    elif r['duplicate_status'] == 'UNIQUE': stats['unique_count'] += 1
                    elif r['duplicate_status'] == 'NO_EXIF': stats['no_exif_count'] += 1

                # Phase 3: XMP generation
                if self.config.get('generate_xmp', True):
                    self.progress.emit(len(image_files), len(image_files), "Generating XMP files...")
                    try:
                        xmp_stats = generate_all_xmp_sidecars(results, debug=False)
                        stats['xmp_stats'] = xmp_stats
                    except Exception as xmp_error:
                        stats['xmp_stats'] = {'written': 0, 'failed': len(results), 'error': str(xmp_error)}

                total_time = time.time() - start_time
                self.finished.emit(results, stats, total_time)
            else:
                # Cancelled - still emit finished with partial results
                total_time = time.time() - start_time
                self.finished.emit(results, stats, total_time)

        except Exception as e:
            self.error.emit(str(e))


class PhotoCullingGUI(QMainWindow):
    """Main application window."""

    def __init__(self):
        super().__init__()
        self.results = []
        self.worker = None
        self.init_ui()

    def init_ui(self):
        self.setWindowTitle("AI Photo Culling - AWS Rekognition")
        self.setMinimumSize(1200, 800)
        self.setStyleSheet(self.get_stylesheet())

        # Central widget
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setSpacing(10)
        layout.setContentsMargins(15, 15, 15, 15)

        # Top bar - folder selection
        top_bar = self.create_top_bar()
        layout.addWidget(top_bar)

        # Main content splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left panel - settings & stats
        left_panel = self.create_left_panel()
        splitter.addWidget(left_panel)

        # Right panel - results table & log
        right_panel = self.create_right_panel()
        splitter.addWidget(right_panel)

        splitter.setSizes([300, 900])
        layout.addWidget(splitter)

        # Status bar
        self.statusBar().showMessage("Ready - Select a folder to begin")

    def create_top_bar(self):
        frame = QFrame()
        frame.setObjectName("topBar")
        layout = QHBoxLayout(frame)

        # Folder path
        self.folder_label = QLabel("No folder selected")
        self.folder_label.setObjectName("folderLabel")
        layout.addWidget(self.folder_label, 1)

        # Browse button
        self.browse_btn = QPushButton("📁 Select Folder")
        self.browse_btn.setObjectName("primaryBtn")
        self.browse_btn.clicked.connect(self.browse_folder)
        layout.addWidget(self.browse_btn)

        # Start button
        self.start_btn = QPushButton("▶ Start Analysis")
        self.start_btn.setObjectName("successBtn")
        self.start_btn.clicked.connect(self.start_analysis)
        self.start_btn.setEnabled(False)
        layout.addWidget(self.start_btn)

        # Cancel button
        self.cancel_btn = QPushButton("⏹ Cancel")
        self.cancel_btn.setObjectName("dangerBtn")
        self.cancel_btn.clicked.connect(self.cancel_analysis)
        self.cancel_btn.setEnabled(False)
        layout.addWidget(self.cancel_btn)

        return frame

    def create_left_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)

        # Settings group
        settings_group = QGroupBox("⚙️ Settings")
        settings_layout = QVBoxLayout(settings_group)

        # Blur threshold
        blur_layout = QHBoxLayout()
        blur_layout.addWidget(QLabel("Blur Threshold:"))
        self.blur_spin = QDoubleSpinBox()
        self.blur_spin.setRange(10, 500)
        self.blur_spin.setValue(CONFIG['blur_threshold'])
        blur_layout.addWidget(self.blur_spin)
        settings_layout.addLayout(blur_layout)

        # Duplicate threshold
        dup_layout = QHBoxLayout()
        dup_layout.addWidget(QLabel("Burst Window (sec):"))
        self.dup_spin = QDoubleSpinBox()
        self.dup_spin.setRange(0.5, 10)
        self.dup_spin.setValue(CONFIG['duplicate_time_threshold'])
        dup_layout.addWidget(self.dup_spin)
        settings_layout.addLayout(dup_layout)

        # XMP checkbox
        self.xmp_check = QCheckBox("Generate XMP (Lightroom)")
        self.xmp_check.setChecked(CONFIG['generate_xmp'])
        settings_layout.addWidget(self.xmp_check)

        layout.addWidget(settings_group)

        # Stats group
        stats_group = QGroupBox("📊 Statistics")
        stats_layout = QVBoxLayout(stats_group)
        self.stats_label = QLabel("No analysis yet")
        self.stats_label.setWordWrap(True)
        stats_layout.addWidget(self.stats_label)
        layout.addWidget(stats_group)

        # Progress group
        progress_group = QGroupBox("📈 Progress")
        progress_layout = QVBoxLayout(progress_group)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(True)
        progress_layout.addWidget(self.progress_bar)
        self.progress_label = QLabel("Waiting...")
        progress_layout.addWidget(self.progress_label)
        layout.addWidget(progress_group)

        layout.addStretch()
        return panel

    def create_right_panel(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)

        # Tabs for results and log
        tabs = QTabWidget()

        # Results table tab
        results_tab = QWidget()
        results_layout = QVBoxLayout(results_tab)
        self.table = QTableWidget()
        self.table.setColumnCount(10)
        self.table.setHorizontalHeaderLabels([
            "Filename", "Type", "Stars", "Blur", "Status",
            "Faces", "Eyes", "Duplicate", "Group", "Time"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        results_layout.addWidget(self.table)
        tabs.addTab(results_tab, "📋 Results")

        # Log tab
        log_tab = QWidget()
        log_layout = QVBoxLayout(log_tab)
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 9))
        log_layout.addWidget(self.log_text)
        tabs.addTab(log_tab, "📝 Log")

        layout.addWidget(tabs)

        # Export buttons
        export_layout = QHBoxLayout()
        self.export_excel_btn = QPushButton("📊 Export Excel")
        self.export_excel_btn.clicked.connect(self.export_excel)
        self.export_excel_btn.setEnabled(False)
        export_layout.addWidget(self.export_excel_btn)
        
        # Organize buttons
        self.organize_move_btn = QPushButton("📂 Organize (Move)")
        self.organize_move_btn.setObjectName("successBtn")
        self.organize_move_btn.clicked.connect(lambda: self.organize_photos(copy_mode=False))
        self.organize_move_btn.setEnabled(False)
        self.organize_move_btn.setToolTip("Move photos to _KEEP, _REVIEW, _REJECT folders")
        export_layout.addWidget(self.organize_move_btn)
        
        self.organize_copy_btn = QPushButton("📁 Organize (Copy)")
        self.organize_copy_btn.clicked.connect(lambda: self.organize_photos(copy_mode=True))
        self.organize_copy_btn.setEnabled(False)
        self.organize_copy_btn.setToolTip("Copy photos to _KEEP, _REVIEW, _REJECT folders (keeps originals)")
        export_layout.addWidget(self.organize_copy_btn)
        
        export_layout.addStretch()
        layout.addLayout(export_layout)

        return panel

    def get_stylesheet(self):
        return """
            QMainWindow { background-color: #1e1e2e; }
            QWidget { color: #cdd6f4; font-size: 12px; }
            QGroupBox { 
                font-weight: bold; 
                border: 1px solid #45475a; 
                border-radius: 8px; 
                margin-top: 10px; 
                padding-top: 10px;
                background-color: #313244;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; }
            #topBar { background-color: #313244; border-radius: 8px; padding: 10px; }
            #folderLabel { font-size: 13px; color: #a6adc8; }
            QPushButton {
                padding: 8px 16px;
                border-radius: 6px;
                font-weight: bold;
                border: none;
            }
            #primaryBtn { background-color: #89b4fa; color: #1e1e2e; }
            #primaryBtn:hover { background-color: #b4befe; }
            #successBtn { background-color: #a6e3a1; color: #1e1e2e; }
            #successBtn:hover { background-color: #94e2d5; }
            #successBtn:disabled { background-color: #45475a; color: #6c7086; }
            #dangerBtn { background-color: #f38ba8; color: #1e1e2e; }
            #dangerBtn:hover { background-color: #eba0ac; }
            #dangerBtn:disabled { background-color: #45475a; color: #6c7086; }
            QTableWidget {
                background-color: #313244;
                border: 1px solid #45475a;
                border-radius: 6px;
                gridline-color: #45475a;
            }
            QTableWidget::item { padding: 5px; }
            QTableWidget::item:selected { background-color: #89b4fa; color: #1e1e2e; }
            QHeaderView::section {
                background-color: #45475a;
                padding: 8px;
                border: none;
                font-weight: bold;
            }
            QProgressBar {
                border: none;
                border-radius: 4px;
                background-color: #45475a;
                text-align: center;
            }
            QProgressBar::chunk { background-color: #a6e3a1; border-radius: 4px; }
            QTextEdit {
                background-color: #313244;
                border: 1px solid #45475a;
                border-radius: 6px;
            }
            QSpinBox, QDoubleSpinBox {
                background-color: #45475a;
                border: none;
                border-radius: 4px;
                padding: 5px;
            }
            QCheckBox::indicator { width: 18px; height: 18px; }
            QTabWidget::pane { border: 1px solid #45475a; border-radius: 6px; }
            QTabBar::tab {
                background-color: #313244;
                padding: 8px 16px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
            }
            QTabBar::tab:selected { background-color: #45475a; }
        """

    def browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Photo Folder")
        if folder:
            self.folder_path = folder
            self.folder_label.setText(f"📁 {folder}")
            self.start_btn.setEnabled(True)
            self.log(f"Selected folder: {folder}")

            # Count images
            all_ext = CONFIG['supported_extensions'] | CONFIG['raw_extensions']
            count = len([f for f in Path(folder).iterdir() if f.suffix.lower() in all_ext])
            self.log(f"Found {count} images")
            self.statusBar().showMessage(f"Ready - {count} images found")

    def start_analysis(self):
        if not hasattr(self, 'folder_path'):
            return

        # Update config
        CONFIG['blur_threshold'] = self.blur_spin.value()
        CONFIG['duplicate_time_threshold'] = self.dup_spin.value()
        CONFIG['generate_xmp'] = self.xmp_check.isChecked()

        # Clear previous results
        self.table.setRowCount(0)
        self.results = []
        self.progress_bar.setValue(0)

        # UI state
        self.start_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.export_excel_btn.setEnabled(False)

        self.log("=" * 50)
        self.log("Starting analysis...")
        self.log(f"Blur threshold: {CONFIG['blur_threshold']}")
        self.log(f"Burst window: {CONFIG['duplicate_time_threshold']}s")

        # Start worker
        self.worker = AnalysisWorker(self.folder_path, CONFIG)
        self.worker.progress.connect(self.on_progress)
        self.worker.image_done.connect(self.on_image_done)
        self.worker.finished.connect(self.on_finished)
        self.worker.error.connect(self.on_error)
        self.worker.start()

    def cancel_analysis(self):
        if self.worker:
            self.worker.cancel()
            self.log("Cancelling...")

    def on_progress(self, current, total, message):
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(current)
        self.progress_label.setText(message)
        self.statusBar().showMessage(f"Processing {current}/{total}")

    def on_image_done(self, result):
        row = self.table.rowCount()
        self.table.insertRow(row)

        # Populate row
        self.table.setItem(row, 0, QTableWidgetItem(result['filename']))
        self.table.setItem(row, 1, QTableWidgetItem("RAW" if result.get('is_raw') else "IMG"))

        stars = result.get('star_rating', 0)
        star_item = QTableWidgetItem("★" * stars + "☆" * (5 - stars))
        # Color code stars based on rating
        if stars >= 4:
            star_item.setForeground(QColor("#f9e2af"))  # Gold/yellow for high ratings
        elif stars >= 2:
            star_item.setForeground(QColor("#89b4fa"))  # Blue for medium ratings
        else:
            star_item.setForeground(QColor("#6c7086"))  # Gray for low ratings
        self.table.setItem(row, 2, star_item)

        self.table.setItem(row, 3, QTableWidgetItem(f"{result['blur_score']:.1f}"))

        status_item = QTableWidgetItem(result['blur_status'])
        if result['blur_status'] == 'SHARP':
            status_item.setBackground(QColor("#a6e3a1"))
            status_item.setForeground(QColor("#1e1e2e"))  # Dark text for visibility
        elif result['blur_status'] == 'BLURRY':
            status_item.setBackground(QColor("#f38ba8"))
            status_item.setForeground(QColor("#1e1e2e"))  # Dark text for visibility
        self.table.setItem(row, 4, status_item)

        self.table.setItem(row, 5, QTableWidgetItem(str(result['num_faces'])))

        eye_item = QTableWidgetItem(result['eye_status'])
        if result['eye_status'] == 'BLINK':
            eye_item.setBackground(QColor("#fab387"))
            eye_item.setForeground(QColor("#1e1e2e"))  # Dark text for visibility
        elif result['eye_status'] == 'OPEN':
            eye_item.setBackground(QColor("#a6e3a1"))
            eye_item.setForeground(QColor("#1e1e2e"))  # Dark text for visibility
        self.table.setItem(row, 6, eye_item)

        dup_item = QTableWidgetItem(result.get('duplicate_status', '-'))
        dup_status = result.get('duplicate_status', '-')
        if dup_status == 'KEEP':
            dup_item.setBackground(QColor("#a6e3a1"))
            dup_item.setForeground(QColor("#1e1e2e"))  # Dark text for visibility
        elif dup_status == 'DUPLICATE':
            dup_item.setBackground(QColor("#f38ba8"))
            dup_item.setForeground(QColor("#1e1e2e"))  # Dark text for visibility
        elif dup_status == 'UNIQUE':
            dup_item.setBackground(QColor("#89b4fa"))
            dup_item.setForeground(QColor("#1e1e2e"))  # Dark text for visibility
        self.table.setItem(row, 7, dup_item)
        self.table.setItem(row, 8, QTableWidgetItem(str(result.get('group_id', '-'))))

        ts = result.get('timestamp')
        self.table.setItem(row, 9, QTableWidgetItem(ts.strftime("%H:%M:%S") if ts else "-"))

    def refresh_table(self, results):
        """Refresh table with final results (includes duplicate/star info)."""
        self.table.setRowCount(0)
        QApplication.processEvents()  # Keep UI responsive
        for result in results:
            self.on_image_done(result)
        QApplication.processEvents()  # Keep UI responsive

    def on_finished(self, results, stats, total_time):
        self.results = results
        self.start_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.export_excel_btn.setEnabled(True)

        # Update stats display
        stats_text = f"""
<b>Total:</b> {len(results)} images<br>
<br>
<b>Blur Analysis:</b><br>
• Sharp: {stats['sharp_count']} ✓<br>
• Blurry: {stats['blurry_count']} ✗<br>
<br>
<b>Face/Blink (AWS):</b><br>
• Eyes Open: {stats['open_count']} ✓<br>
• Blinks: {stats['blink_count']} ✗<br>
• No Face: {stats['no_face_count']}<br>
<br>
<b>Duplicates:</b><br>
• Groups: {stats['duplicate_groups']}<br>
• Duplicates: {stats['duplicates_found']} ✗<br>
<br>
<b>Time:</b> {total_time:.1f}s<br>
<b>Cost:</b> ~${len(results) * 0.001:.2f}
"""
        self.stats_label.setText(stats_text)

        self.log("=" * 50)
        self.log(f"Analysis complete!")
        self.log(f"Total time: {total_time:.1f} seconds")
        self.log(f"Sharp: {stats['sharp_count']}, Blurry: {stats['blurry_count']}")
        self.log(f"Blinks: {stats['blink_count']}, Duplicates: {stats['duplicates_found']}")

        if stats.get('xmp_stats'):
            self.log(f"XMP files generated: {stats['xmp_stats']['written']}")

        self.progress_label.setText("Complete!")
        self.statusBar().showMessage(f"Done - {len(results)} images analyzed in {total_time:.1f}s")

        # Enable organize buttons
        self.organize_move_btn.setEnabled(True)
        self.organize_copy_btn.setEnabled(True)

        # Refresh table with final results (duplicate info + star ratings)
        self.refresh_table(results)

    def on_error(self, error_msg):
        self.log(f"ERROR: {error_msg}")
        self.start_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        QMessageBox.critical(self, "Error", error_msg)

    def organize_photos(self, copy_mode=False):
        """Organize photos into _KEEP, _REVIEW, _REJECT folders."""
        if not self.results or not hasattr(self, 'folder_path'):
            return
        
        mode_text = "copy" if copy_mode else "move"
        reply = QMessageBox.question(
            self, 
            "Organize Photos",
            f"This will {mode_text} photos into:\n\n"
            f"📁 _KEEP/ - 5★ perfect photos\n"
            f"📁 _REVIEW/ - 2-4★ photos needing review\n"
            f"📁 _REJECT/ - 1★ and below\n\n"
            f"{'Original files will be preserved.' if copy_mode else 'Original files will be MOVED.'}\n\n"
            f"Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if reply == QMessageBox.StandardButton.Yes:
            try:
                self.log(f"Organizing photos ({mode_text} mode)...")
                stats = organize_photos_by_rating(
                    self.results, 
                    self.folder_path, 
                    copy_mode=copy_mode,
                    debug=False
                )
                
                self.log(f"Organization complete!")
                self.log(f"  _KEEP/: {stats['keep']} photos (5★)")
                self.log(f"  _REVIEW/: {stats['review']} photos (2-4★)")
                self.log(f"  _REJECT/: {stats['reject']} photos (0-1★)")
                if stats['failed'] > 0:
                    self.log(f"  Failed: {stats['failed']}")
                
                QMessageBox.information(
                    self, 
                    "Organize Complete",
                    f"Photos organized successfully!\n\n"
                    f"📁 _KEEP/: {stats['keep']} photos\n"
                    f"📁 _REVIEW/: {stats['review']} photos\n"
                    f"📁 _REJECT/: {stats['reject']} photos"
                )
                
            except Exception as e:
                self.log(f"Organize error: {e}")
                QMessageBox.critical(self, "Error", f"Organization failed: {e}")

    def export_excel(self):
        if not self.results:
            return
        try:
            # Compute stats from results
            stats = {
                'sharp_count': sum(1 for r in self.results if r.get('blur_status') == 'SHARP'),
                'blurry_count': sum(1 for r in self.results if r.get('blur_status') == 'BLURRY'),
                'error_count': sum(1 for r in self.results if r.get('blur_status') not in ('SHARP', 'BLURRY')),
                'open_count': sum(1 for r in self.results if r.get('eye_status') == 'OPEN'),
                'blink_count': sum(1 for r in self.results if r.get('eye_status') == 'BLINK'),
                'no_face_count': sum(1 for r in self.results if r.get('eye_status') == 'NO FACE'),
                'duplicate_groups': sum(1 for r in self.results if r.get('duplicate_status') == 'KEEP'),
                'duplicates_found': sum(1 for r in self.results if r.get('duplicate_status') == 'DUPLICATE'),
                'unique_count': sum(1 for r in self.results if r.get('duplicate_status') == 'UNIQUE'),
            }
            generate_excel_report(self.results, self.folder_path, 0, stats)
            self.log("Excel report exported!")
            QMessageBox.information(self, "Export", "Excel report saved successfully!")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Export failed: {e}")

    def log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.append(f"[{timestamp}] {message}")


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = PhotoCullingGUI()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
