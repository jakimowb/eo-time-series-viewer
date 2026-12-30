from qgis.PyQt.QtTest import QSignalSpy
from qgis.PyQt.QtWidgets import QComboBox, QDoubleSpinBox, QSpinBox, QUndoView, QWidget
from qgis.core import (QgsAnnotationLayer, QgsApplication, QgsNullSymbolRenderer, QgsProject, QgsRasterLayer,
                       QgsSingleSymbolRenderer, QgsVectorLayer)
from qgis.gui import (QgsMapLayerStyleManagerWidget, QgsRasterHistogramWidget, QgsRasterTransparencyWidget,
                      QgsRendererPropertiesDialog, QgsRendererRasterPropertiesWidget)

from eotimeseriesviewer import initAll
from eotimeseriesviewer.layerstyling import LayerStylingPanel, LayerStylingWidget
from eotimeseriesviewer.main import EOTimeSeriesViewer
from eotimeseriesviewer.temporalprofile.temporalprofile import TPF_EDITOR_WIDGET_KEY
from eotimeseriesviewer.tests import EOTSVTestCase, start_app
from example.Images import Img_2014_05_07_LC82270652014127LGN00_BOA as IMAGE

start_app()
initAll()


class TestLayerStyling(EOTSVTestCase):

    def createPanel(self):
        panel = LayerStylingPanel()
        self.addCleanup(panel.close)
        self.addCleanup(panel.setMapLayer, None)
        panel.show()
        self.assertIsInstance(panel.widget(), LayerStylingWidget)
        return panel

    def test_project_selection(self):
        panel = self.createPanel()
        widget = panel.widget()
        combo = widget.layerCombo
        self.assertTrue(combo.isHidden())
        self.assertTrue(widget.settings.isHidden())
        project = QgsProject()
        vector = project.addMapLayer(QgsVectorLayer('Point', 'Points', 'memory'))
        raster = project.addMapLayer(QgsRasterLayer(str(IMAGE), 'Image'))
        annotation = project.addMapLayer(QgsAnnotationLayer('Notes', QgsAnnotationLayer.LayerOptions(
            project.transformContext())))
        panel.setProject(project)
        self.assertIs(panel.project(), project)
        self.assertTrue(combo.isVisible())
        self.assertEqual({combo.layer(i) for i in range(combo.count())}, {vector, raster})
        combo.setLayer(vector)
        self.assertIs(panel.mapLayer(), vector)
        panel.setMapLayer(raster)
        self.assertIs(combo.currentLayer(), raster)
        self.assertTrue(widget.settings.isVisible())
        panel.setMapLayer(None)
        self.assertIsNone(combo.currentLayer())
        self.assertFalse(widget.settings.isVisible())
        panel.setMapLayer(annotation)
        self.assertIsNone(panel.mapLayer())
        panel.setMapLayer(vector)
        project.removeMapLayer(vector)
        self.assertIs(panel.mapLayer(), combo.currentLayer())
        other = QgsProject()
        panel.setProject(other)
        self.assertIsNone(panel.mapLayer())
        other.addMapLayer(QgsVectorLayer('LineString', 'Roads', 'memory'))
        self.assertEqual(combo.count(), 1)
        self.assertIs(panel.mapLayer(), combo.currentLayer())
        panel.setProject(None)
        self.assertTrue(combo.isHidden())
        panel.setMapLayer(raster)
        other.clear()
        self.assertIs(panel.mapLayer(), raster)
        project.clear()
        self.assertIsNone(panel.mapLayer())
        self.assertFalse(widget.settings.isVisible())

    def test_example_profiles_symbology(self):
        viewer = EOTimeSeriesViewer()
        try:
            viewer.loadExampleTimeSeries(loadAsync=True)
            self.taskManagerProcessEvents()
            layer = viewer.project().mapLayersByName('example_profiles')[0]
            # The sidecar QML defines forms only. The layer must already draw
            # before the styling panel is opened.
            self.assertIsInstance(layer.renderer(), QgsSingleSymbolRenderer)
            field = layer.fields().indexOf('profiles')
            self.assertGreaterEqual(field, 0)
            self.assertEqual(layer.editorWidgetSetup(field).type(), TPF_EDITOR_WIDGET_KEY)

            viewer.show()
            panel = viewer.ui.dockLayerStyling
            panel.raise_()
            viewer.setCurrentLayer(layer)
            widget = panel.widget()
            combo = widget.stack.mainPanel().findChild(QComboBox, 'cboRenderers')
            self.assertEqual(combo.currentData(), 'singleSymbol')
            combo.setCurrentIndex(combo.findData('categorizedSymbol'))
            widget.apply()
            self.assertEqual(layer.renderer().type(), 'categorizedSymbol')
            widget.undoButton.click()
            self.assertIsInstance(layer.renderer(), QgsSingleSymbolRenderer)
            self.assertEqual(layer.editorWidgetSetup(field).type(), TPF_EDITOR_WIDGET_KEY)
        finally:
            viewer.close()

    def test_missing_renderer(self):
        panel = self.createPanel()
        layer = QgsVectorLayer('Point', 'Points', 'memory')
        layer.setRenderer(None)
        panel.setMapLayer(layer)
        self.assertIsInstance(layer.renderer(), QgsSingleSymbolRenderer)
        # QGIS's deliberate "No Symbols" choice is itself a valid renderer.
        layer.setRenderer(QgsNullSymbolRenderer())
        self.assertIsInstance(layer.renderer(), QgsNullSymbolRenderer)

    def test_vector_style_and_history(self):
        panel = self.createPanel()
        widget = panel.widget()
        layer = QgsVectorLayer('Point?field=name:string', 'Points', 'memory')
        panel.setMapLayer(layer)
        renderer = widget.stack.mainPanel().widget()
        self.assertIsInstance(renderer, QgsRendererPropertiesDialog)
        widget.liveUpdate.setChecked(False)
        opacity = renderer.findChild(QWidget, 'mOpacityWidget').findChild(QDoubleSpinBox)
        opacity.setValue(45)
        self.assertEqual(layer.opacity(), 1)
        widget.applyButton.click()
        self.assertAlmostEqual(layer.opacity(), 0.45)

        widget.tabs.setCurrentIndex(1)
        labels = widget.stack.mainPanel()
        labels.field.setField('name')
        labels.enabledBox.setChecked(True)
        widget.applyButton.click()
        self.assertTrue(layer.labelsEnabled())
        self.assertEqual(layer.labeling().settings().fieldName, 'name')

        panel.setMapLayer(None)
        panel.setMapLayer(layer)
        widget.tabs.setCurrentIndex(5)
        self.assertIsInstance(widget.stack.mainPanel().widget(), QUndoView)
        widget.undoButton.click()
        self.assertFalse(layer.labelsEnabled())
        widget.undoButton.click()
        self.assertEqual(layer.opacity(), 1)
        widget.redoButton.click()
        self.assertAlmostEqual(layer.opacity(), 0.45)
        widget.tabs.setCurrentIndex(4)
        self.assertIsInstance(widget.stack.mainPanel(), QgsMapLayerStyleManagerWidget)

    def test_raster_live_update(self):
        panel = self.createPanel()
        widget = panel.widget()
        layer = QgsRasterLayer(str(IMAGE), 'Image')
        panel.setMapLayer(layer)
        renderer = widget.stack.mainPanel()
        self.assertIsInstance(renderer, QgsRendererRasterPropertiesWidget)
        self.assertFalse(widget.tabs.isTabVisible(1))
        changes = QSignalSpy(widget.styleChanged)
        renderer.findChild(QSpinBox, 'mBrightnessSpinBox').setValue(35)
        self.assertTrue(changes.wait(2000))
        self.assertEqual(layer.brightnessFilter().brightness(), 35)
        widget.tabs.setCurrentIndex(2)
        transparency = widget.stack.mainPanel()
        self.assertIsInstance(transparency, QgsRasterTransparencyWidget)
        transparency.findChild(QWidget, 'mOpacityWidget').findChild(QDoubleSpinBox).setValue(60)
        widget.apply()
        self.assertAlmostEqual(layer.renderer().opacity(), 0.6)
        widget.undoButton.click()
        self.assertAlmostEqual(layer.renderer().opacity(), 1)
        widget.tabs.setCurrentIndex(3)
        self.assertIsInstance(widget.stack.mainPanel(), QgsRasterHistogramWidget)

    def test_follow_viewer_layer(self):
        viewer = EOTimeSeriesViewer()
        try:
            viewer.addTimeSeriesImages([str(IMAGE)], loadAsync=False)
            panel = viewer.ui.dockLayerStyling
            self.assertIn(panel.toggleViewAction(), viewer.ui.menuPanels.actions())
            self.assertTrue(panel.widget().layerCombo.isHidden())
            first = viewer.mapViews()[0]
            proxy = first.sensorProxyLayers()[0]
            viewer.show()
            panel.raise_()
            first.setCurrentLayer(proxy)
            self.assertIs(panel.mapLayer(), proxy)
            panel.widget().stack.mainPanel().findChild(QSpinBox, 'mBrightnessSpinBox').setValue(23)
            panel.widget().apply()
            viewer.mapWidget().timedRefresh(load_async=False)
            self.assertIsNot(viewer.currentLayer(), proxy)
            self.assertIs(panel.mapLayer(), viewer.currentLayer())
            self.assertEqual(panel.mapLayer().brightnessFilter().brightness(), 23)
            QgsApplication.processEvents()
            renderer = panel.widget().stack.mainPanel()
            self.assertIsInstance(renderer, QgsRendererRasterPropertiesWidget)
            renderer.findChild(QSpinBox, 'mBrightnessSpinBox').setValue(42)
            # Switching pages before the live update timer fires must keep the edit.
            panel.widget().tabs.setCurrentIndex(2)
            self.assertEqual(proxy.brightnessFilter().brightness(), 42)
            transparency = panel.widget().stack.mainPanel()
            transparency.findChild(QWidget, 'mOpacityWidget').findChild(QDoubleSpinBox).setValue(60)
            panel.widget().apply()
            self.assertAlmostEqual(proxy.renderer().opacity(), 0.6)

            vector = QgsVectorLayer('Point', 'Points', 'memory')
            viewer.addMapLayers([vector])
            first.setCurrentLayer(vector)
            self.assertIs(panel.mapLayer(), vector)
            second = viewer.createMapView('Other')
            viewer.mapWidget().setCurrentMapView(second)
            self.assertIs(panel.mapLayer(), viewer.currentLayer())
            viewer.mapWidget().setCurrentMapView(first)
            self.assertIs(panel.mapLayer(), vector)
            first.setCurrentLayer(None)
            self.assertIsNone(panel.mapLayer())
        finally:
            viewer.close()
