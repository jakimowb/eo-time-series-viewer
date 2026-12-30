import csv
import json
from datetime import datetime
from unittest.mock import patch

from qgis.PyQt.QtWidgets import QDialog, QDialogButtonBox, QMessageBox
from qgis.core import QgsProject, QgsVectorLayer, edit

from eotimeseriesviewer import initAll
from eotimeseriesviewer.qgispluginsupport.qps.speclib.core import create_profile_field
from eotimeseriesviewer.temporalprofile.datetimeplot import DateTimePlotDataItem
from eotimeseriesviewer.temporalprofile.export import SaveTemporalProfilesDialog
from eotimeseriesviewer.temporalprofile.temporalprofile import TemporalProfileUtils
from eotimeseriesviewer.temporalprofile.visualization import TemporalProfileDock
from eotimeseriesviewer.tests import EOTSVTestCase, TestObjects, start_app
from eotimeseriesviewer.timeseries.timeseries import TimeSeries

start_app()
initAll()


class TestProfileExport(EOTSVTestCase):
    def setUp(self):
        super().setUp()
        self.directory = self.createTestOutputDirectory(cleanup=True)
        self.project = QgsProject()
        self.layer = TestObjects.createProfileLayer()
        self.project.addMapLayer(self.layer)
        self.dock = TemporalProfileDock()
        self.addCleanup(self.dock.close)
        self.addCleanup(self.dock.mVis.removeAllLayerConnections)
        self.dock.setTimeSeries(TimeSeries())
        self.dock.setProject(self.project)
        self.dock.mVis.updatePlot()
        self.assertTrue(self.dock.mVis.selectLayer(self.layer))

    def openDialog(self):
        self.assertTrue(self.dock.actionSaveTemporalProfiles.isEnabled())
        self.dock.actionSaveTemporalProfiles.trigger()
        dialog = self.dock.findChild(SaveTemporalProfilesDialog)
        self.assertIsInstance(dialog, SaveTemporalProfilesDialog)
        self.assertTrue(dialog.isVisible())
        return dialog

    def save(self, dialog):
        button = dialog.buttons.button(QDialogButtonBox.StandardButton.Save)
        self.assertTrue(button.isEnabled())
        with patch.object(QMessageBox, 'warning') as warning:
            button.click()
            warning.assert_not_called()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_save_layer(self):
        self.dock.actionShowSelectedProfileOnly.setChecked(True)
        dialog = self.openDialog()
        path = self.directory / 'profiles.gpkg'
        self.assertFalse(dialog.selectedOnly.isEnabled())
        dialog.fileWidget.setFilePath(str(path.with_suffix('')))
        dialog.formatCombo.setCurrentIndex(dialog.formatCombo.findData('.csv'))
        self.assertFalse(dialog.buttons.button(QDialogButtonBox.StandardButton.Save).isEnabled())
        dialog.formatCombo.setCurrentIndex(0)
        self.save(dialog)
        output = QgsVectorLayer(str(path), 'Saved profiles', 'ogr')
        self.assertTrue(output.isValid())
        self.assertTrue(TemporalProfileUtils.isProfileLayer(output))
        self.assertEqual(output.crs(), self.layer.crs())
        self.assertEqual(output.featureCount(), self.layer.featureCount())
        for feature in self.layer.getFeatures():
            saved = output.getFeature(feature.id())
            self.assertEqual(saved['profile'], feature['profile'])
            self.assertTrue(saved.geometry().isExactlyEqual(feature.geometry()))

    def test_save_selected_geojson(self):
        self.dock.mTreeView.clearSelection()
        plot = self.dock.mPlotWidget
        item = list(plot.plotItem.dateTimePlotDataItems())[1]
        plot.onCurveClicked(item.curve, None)
        feature = self.layer.getFeature(item.mFeatureID)
        dialog = self.openDialog()
        self.assertTrue(dialog.selectedOnly.isEnabled())
        dialog.selectedOnly.setChecked(True)
        dialog.formatCombo.setCurrentIndex(dialog.formatCombo.findData('.geojson'))
        path = self.directory / 'selected.geojson'
        dialog.fileWidget.setFilePath(str(path))
        self.save(dialog)
        data = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(data['type'], 'FeatureCollection')
        self.assertEqual(len(data['features']), 1)
        self.assertEqual(data['features'][0]['properties']['profile'], feature['profile'])
        self.assertTrue(path.with_suffix('.qml').is_file())
        saved = QgsVectorLayer(str(path), 'Selected', 'ogr')
        self.assertTrue(TemporalProfileUtils.isProfileLayer(saved))
        self.assertEqual(next(saved.getFeatures())['profile'], feature['profile'])

    def test_save_selected_geopackage(self):
        items = list(self.dock.mPlotWidget.plotItem.dateTimePlotDataItems())
        items[1].setSelected(True)
        items[2].setSelected(True)
        dialog = self.openDialog()
        dialog.selectedOnly.setChecked(True)
        path = self.directory / 'selected.gpkg'
        dialog.fileWidget.setFilePath(str(path))
        self.save(dialog)
        self.assertEqual(self.layer.selectedFeatureCount(), 0)
        saved = QgsVectorLayer(str(path), 'Selected', 'ogr')
        self.assertTrue(TemporalProfileUtils.isProfileLayer(saved))
        self.assertCountEqual([f['fid'] for f in saved.getFeatures()], [item.mFeatureID for item in items[1:]])

    def test_csv_selected_only_excludes_profile_fields(self):
        field = create_profile_field('spectrum')
        with edit(self.layer):
            self.assertTrue(self.layer.addAttribute(field))
        self.layer.setEditorWidgetSetup(self.layer.fields().indexOf('spectrum'), field.editorWidgetSetup())
        items = list(self.dock.mPlotWidget.plotItem.dateTimePlotDataItems())
        items[1].setSelected(True)
        dialog = self.openDialog()
        dialog.selectedOnly.setChecked(True)
        dialog.formatCombo.setCurrentIndex(dialog.formatCombo.findData('.csv'))
        path = self.directory / 'selected.csv'
        dialog.fileWidget.setFilePath(str(path))
        self.save(dialog)
        with path.open(encoding='utf-8', newline='') as stream:
            header, row = csv.reader(stream)
        self.assertEqual(header[:2], ['fid', 'notes'])
        self.assertEqual(header[2:], [datetime.fromtimestamp(x).isoformat() for x in sorted(set(items[1].xData))])
        self.assertEqual(int(row[0]), items[1].mFeatureID)

    def test_save_csv_selected_view(self):
        feature = next(self.layer.getFeatures())
        notes = 'Über, "forest"\nwater'
        with edit(self.layer):
            feature['notes'] = notes
            self.assertTrue(self.layer.updateFeature(feature))
        self.layer.selectByIds([feature.id()])
        self.dock.actionShowSelectedProfileOnly.setChecked(True)
        second = self.dock.mVis.createVisualization()
        for sensor in second.sensorItems():
            sensor.mPBand.setExpression('b(1) * 2')
        self.dock.mVis.updatePlot()
        self.dock.mTreeView.selectAll()
        dialog = self.openDialog()
        self.assertEqual(dialog.sourceCombo.count(), 2)
        self.assertTrue(dialog.selectedOnly.isEnabled())
        dialog.sourceCombo.setCurrentIndex(1)
        dialog.fileWidget.setFilePath(str(self.directory / 'values.gpkg'))
        dialog.formatCombo.setCurrentIndex(dialog.formatCombo.findData('.csv'))
        self.save(dialog)
        with (self.directory / 'values.csv').open(encoding='utf-8', newline='') as stream:
            header, row = csv.reader(stream)
        fields = ['fid', 'notes']
        self.assertEqual(header[:len(fields)], fields)
        self.assertEqual(row[fields.index('notes')], notes)
        self.assertNotIn('profile', header)
        first = next(self.dock.mPlotWidget.plotItem.dateTimePlotDataItems())
        expected = sorted(zip(first.xData, first.yData))
        self.assertEqual(header[len(fields):], [datetime.fromtimestamp(x).isoformat() for x, y in expected])
        self.assertEqual([float(y) for y in row[len(fields):]], [y * 2 for x, y in expected])

    def test_existing_geopackage(self):
        original = self.directory / 'original.gpkg'
        destination = self.directory / 'new_profiles.gpkg'
        TemporalProfileUtils.save_profile_layer(self.layer, original)
        original.rename(destination)
        dialog = self.openDialog()
        dialog.fileWidget.setFilePath(str(destination))
        with patch.object(QMessageBox, 'question') as question:
            self.save(dialog)
            question.assert_not_called()
        for name in ('original', 'new_profiles'):
            layer = QgsVectorLayer(f'{destination}|layername={name}', name, 'ogr')
            self.assertTrue(TemporalProfileUtils.isProfileLayer(layer))
            self.assertEqual(layer.featureCount(), self.layer.featureCount())

    def test_csv_sparse_dates(self):
        times = [datetime(2024, 1, day, 12, 30, 45, 123000) for day in (1, 2, 3)]
        a, b, c = [date.timestamp() for date in times]
        items = [DateTimePlotDataItem([c, a, a], [1, 2, 3]), DateTimePlotDataItem([b], [4])]
        for item, feature in zip(items, self.layer.getFeatures()):
            item.mFeatureID = feature.id()
        path = self.directory / 'sparse.csv'
        TemporalProfileUtils.save_profile_csv(self.layer, items, path)
        with path.open(encoding='utf-8', newline='') as stream:
            header, first, second = csv.reader(stream)
        self.assertEqual(header[-3:], [date.isoformat() for date in times])
        self.assertCountEqual([first[-3:], second[-3:]], [['[2.0, 3.0]', '', '1.0'], ['', '4.0', '']])

    def test_cancel_overwrite(self):
        path = self.directory / 'values.csv'
        path.write_text('existing data', encoding='utf-8')
        dialog = self.openDialog()
        dialog.formatCombo.setCurrentIndex(dialog.formatCombo.findData('.csv'))
        dialog.fileWidget.setFilePath(str(path))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
            dialog.accept()
        self.assertTrue(dialog.isVisible())
        dialog.reject()
        self.assertEqual(path.read_text(encoding='utf-8'), 'existing data')
