from unittest.mock import patch

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtTest import QSignalSpy
from qgis.PyQt.QtWidgets import QComboBox, QDoubleSpinBox, QSpinBox, QUndoView, QWidget
from qgis.core import (QgsAnnotationLayer, QgsApplication, QgsNullSymbolRenderer, QgsProject, QgsRasterLayer,
                       QgsSingleSymbolRenderer, QgsVectorLayer)
from qgis.gui import (QgsMapCanvas, QgsMapLayerConfigWidget, QgsMapLayerConfigWidgetFactory,
                      QgsMapLayerStyleManagerWidget, QgsRasterHistogramWidget, QgsRasterTransparencyWidget,
                      QgsRendererPropertiesDialog, QgsRendererRasterPropertiesWidget)

from eotimeseriesviewer import initAll
from eotimeseriesviewer.layerstyling import LayerStylingPanel, LayerStylingWidget
from eotimeseriesviewer.main import EOTimeSeriesViewer
from eotimeseriesviewer.qgispluginsupport import qps
from eotimeseriesviewer.qgispluginsupport.qps.layerconfigwidgets.rasterbands import RasterBandConfigWidget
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

    def tabNames(self, widget):
        return [widget.tabs.tabToolTip(i) for i in range(widget.tabs.count())]

    def test_raster_band_factory(self):
        panel = self.createPanel()
        widget = panel.widget()
        layer = QgsRasterLayer(str(IMAGE), 'Image')
        panel.setMapLayer(layer)
        names = self.tabNames(widget)
        self.assertNotIn('GDAL Metadata', names)
        self.assertEqual(names.count('Raster Band'), 1)
        widget.tabs.setCurrentIndex(names.index('Raster Band'))
        bands = widget.stack.mainPanel()
        self.assertIsInstance(bands, RasterBandConfigWidget)
        self.assertTrue(bands.dockMode())
        self.assertIs(bands.mapLayer(), layer)
        self.assertIsInstance(bands.canvas(), QgsMapCanvas)
        original = layer.renderer().redBand()
        changes = QSignalSpy(widget.styleChanged)
        bands.cbR.setBand(4)
        self.assertTrue(changes.wait(2000))
        self.assertEqual(layer.renderer().redBand(), 4)
        widget.undoButton.click()
        self.assertEqual(layer.renderer().redBand(), original)
        widget.redoButton.click()
        self.assertEqual(layer.renderer().redBand(), 4)
        widget.stack.mainPanel().cbR.setBand(5)
        vector = QgsVectorLayer('Point', 'Points', 'memory')
        panel.setMapLayer(vector)
        self.assertEqual(layer.renderer().redBand(), 5)
        self.assertNotIn('Raster Band', self.tabNames(widget))
        panel.setMapLayer(layer)
        self.assertEqual(self.tabNames(widget), names)

    def test_raster_band_without_session_registration(self):
        with patch.object(qps, 'mapLayerConfigWidgetFactories', return_value=[]):
            panel = self.createPanel()
            layer = QgsRasterLayer(str(IMAGE), 'Image')
            panel.setMapLayer(layer)
            self.assertIn('Raster Band', self.tabNames(panel.widget()))

    def test_band_selection_before_first_image(self):
        viewer = EOTimeSeriesViewer()
        try:
            viewer.show()
            viewer.addTimeSeriesImages([str(IMAGE)], loadAsync=False)
            panel = viewer.ui.dockLayerStyling
            panel.raise_()
            view = viewer.mapViews()[0]
            proxy = view.sensorProxyLayers()[0]
            view.setCurrentLayer(proxy)
            widget = panel.widget()
            widget.tabs.setCurrentIndex(self.tabNames(widget).index('Raster Band'))
            widget.stack.mainPanel().cbR.setBand(4)
            viewer.mapWidget().timedRefresh(load_async=False)
            self.assertIsNot(panel.mapLayer(), proxy)
            self.assertEqual(panel.mapLayer().renderer().redBand(), 4)
            self.assertEqual(widget.stack.mainPanel().cbR.currentBand(), 4)
        finally:
            viewer.close()

    def test_dynamic_factory(self):
        class Editor(QgsMapLayerConfigWidget):
            def setMapLayerConfigWidgetContext(self, context):
                self.canvas = context.mapCanvas()
                super().setMapLayerConfigWidgetContext(context)

            def apply(self):
                layer.setOpacity(0.35)

        class Factory(QgsMapLayerConfigWidgetFactory):
            def supportsStyleDock(self):
                return True

            def supportsLayer(self, current):
                return current is layer

            def createWidget(self, current, canvas, dock, parent):
                calls.append((current, canvas, dock))
                return Editor(current, canvas, parent)

        calls = []
        layer = QgsVectorLayer('Point', 'Points', 'memory')
        canvas = QgsMapCanvas()
        self.addCleanup(canvas.close)
        panel = self.createPanel()
        panel.setMapLayer(layer, canvas)
        widget = panel.widget()
        renderer = widget.stack.mainPanel()
        factory = Factory('Test style', QIcon())
        panel.registerMapLayerConfigWidgetFactory(factory)
        panel.registerMapLayerConfigWidgetFactory(factory)
        self.assertIs(widget.stack.mainPanel(), renderer)
        self.assertEqual(calls, [])
        names = self.tabNames(widget)
        self.assertEqual(names.count('Test style'), 1)
        widget.liveUpdate.setChecked(False)
        widget.tabs.setCurrentIndex(names.index('Test style'))
        editor = widget.stack.mainPanel()
        self.assertEqual(calls, [(layer, canvas, True)])
        self.assertTrue(editor.dockMode())
        self.assertIs(editor.canvas, canvas)
        self.assertEqual(layer.opacity(), 1)
        widget.applyButton.click()
        self.assertAlmostEqual(layer.opacity(), 0.35)
        panel.unregisterMapLayerConfigWidgetFactory(factory)
        self.assertNotIn('Test style', self.tabNames(widget))
        self.assertIsInstance(widget.stack.mainPanel().widget(), QgsRendererPropertiesDialog)
        widget.undoButton.click()
        self.assertEqual(layer.opacity(), 1)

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
