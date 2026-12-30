"""Dialog for exporting temporal profile views."""

import csv
from pathlib import Path

from qgis.PyQt.QtWidgets import QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QMessageBox
from qgis.core import QgsVectorFileWriter, QgsVectorLayer
from qgis.gui import QgsFileWidget

from .datetimeplot import DateTimePlotDataItem
from .temporalprofile import TemporalProfileUtils


class SaveTemporalProfilesDialog(QDialog):
    filters = {'.gpkg': 'GeoPackage (*.gpkg)', '.geojson': 'GeoJSON (*.geojson)', '.csv': 'CSV (*.csv)'}

    def __init__(self, sources: list[tuple[str, QgsVectorLayer, list[DateTimePlotDataItem]]], parent=None):
        super().__init__(parent)
        self.setWindowTitle('Save Temporal Profiles')
        self.setMinimumWidth(460)
        self.sources = sources
        self.sourceCombo = QComboBox()
        for label, layer, items in sources:
            self.sourceCombo.addItem(label)
            layer.willBeDeleted.connect(self.reject)
        self.formatCombo = QComboBox()
        self.formatCombo.addItem('Vector layer (GeoPackage)', '.gpkg')
        self.formatCombo.addItem('Vector layer (GeoJSON)', '.geojson')
        self.formatCombo.addItem('CSV (plotted values)', '.csv')
        self.selectedOnly = QCheckBox()
        self.fileWidget = QgsFileWidget()
        self.fileWidget.setStorageMode(QgsFileWidget.StorageMode.SaveFile)
        self.fileWidget.setConfirmOverwrite(False)
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        layout = QFormLayout(self)
        layout.addRow('Profile view', self.sourceCombo)
        layout.addRow('Format', self.formatCombo)
        layout.addRow('File', self.fileWidget)
        layout.addRow(self.selectedOnly)
        layout.addRow(self.description)
        layout.addRow(self.buttons)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.formatCombo.currentIndexChanged.connect(self.updateFormat)
        self.sourceCombo.currentIndexChanged.connect(self.updateState)
        self.selectedOnly.toggled.connect(self.updateState)
        self.fileWidget.fileChanged.connect(self.updateState)
        self.updateFormat()

    def updateFormat(self):
        suffix = self.formatCombo.currentData()
        self.fileWidget.setFilter(self.filters[suffix])
        path = Path(self.fileWidget.filePath())
        if path.suffix.lower() in self.filters:
            self.fileWidget.setFilePath(str(path.with_suffix(suffix)))
        self.updateState()

    def updateState(self):
        _, _, items = self.sources[self.sourceCombo.currentIndex()]
        count = sum(item.isSelected() for item in items)
        self.selectedOnly.setText(f'Export only profiles selected in the plot ({count})')
        self.selectedOnly.setEnabled(count > 0 or self.selectedOnly.isChecked())
        enabled = bool(self.fileWidget.filePath().strip())
        suffix = self.formatCombo.currentData()
        if self.selectedOnly.isChecked() and not count:
            text = 'This view has no selected profiles. Choose another view or clear the selection option.'
            enabled = False
        elif suffix != '.csv':
            scope = 'selected' if self.selectedOnly.isChecked() else 'all'
            text = f'Save {scope} source features with geometry and complete profiles. '
            text += ('The QGIS style is saved alongside the GeoJSON as a .qml file.' if suffix == '.geojson'
                     else 'The layer will use the file name.')
        elif items:
            text = ('Save attributes and plotted values by date and time. '
                    'Spectral and temporal profile fields are excluded.')
        else:
            text = 'This profile view has no plotted values. Show profiles before saving a CSV.'
            enabled = False
        self.description.setText(text)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(enabled)

    def accept(self):
        _, layer, items = self.sources[self.sourceCombo.currentIndex()]
        feature_ids = None
        if self.selectedOnly.isChecked():
            items = [item for item in items if item.isSelected()]
            if not items:
                self.updateState()
                return
            feature_ids = [item.mFeatureID for item in items]
        suffix = self.formatCombo.currentData()
        path = Path(self.fileWidget.filePath().strip()).expanduser()
        if path.suffix.lower() != suffix:
            path = Path(f'{path}{suffix}')
        try:
            if path.resolve() == Path(layer.source().split('|')[0]).resolve():
                raise ValueError('Choose a different file to avoid overwriting the source layer.')
            if suffix == '.gpkg':
                exists = path.exists() and QgsVectorFileWriter.targetLayerExists(str(path), path.stem)
                target = f'layer "{path.stem}" in {path}' if exists else ''
            else:
                paths = [path, path.with_suffix('.qml')] if suffix == '.geojson' else [path]
                target = ' and '.join(str(p) for p in paths if p.exists())
            if target:
                if QMessageBox.question(self, self.windowTitle(), f'Replace {target}?',
                                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                        QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return
            if suffix == '.csv':
                TemporalProfileUtils.save_profile_csv(layer, items, path)
            else:
                TemporalProfileUtils.save_profile_layer(layer, path, feature_ids)
        except (OSError, ValueError, RuntimeError, csv.Error) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        super().accept()
