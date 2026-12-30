from qgis.PyQt.QtWidgets import QWidget
from qgis.core import QgsMapLayer, QgsProject
from qgis.gui import QgsDockWidget, QgsMapCanvas, QgsMapLayerConfigWidgetFactory

from eotimeseriesviewer.qgispluginsupport import qps
from eotimeseriesviewer.qgispluginsupport.qps.layerconfigwidgets.rasterbands import RasterBandConfigWidgetFactory

from .layerstylingwidget import LayerStylingWidget


class LayerStylingPanel(QgsDockWidget):
    """Dockable layer style editor. Leave the project unset to follow an external selection."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName('LayerStylingPanel')
        self.setWindowTitle(self.tr('Layer Styling'))
        self.setWidget(LayerStylingWidget(self))
        # QPS can skip registration when another plugin or a previous session registered this title.
        if not any(isinstance(f, RasterBandConfigWidgetFactory) for f in qps.mapLayerConfigWidgetFactories()):
            self.registerMapLayerConfigWidgetFactory(RasterBandConfigWidgetFactory())

    def registerMapLayerConfigWidgetFactory(self, factory: QgsMapLayerConfigWidgetFactory):
        self.widget().registerMapLayerConfigWidgetFactory(factory)

    def unregisterMapLayerConfigWidgetFactory(self, factory: QgsMapLayerConfigWidgetFactory):
        self.widget().unregisterMapLayerConfigWidgetFactory(factory)

    def setProject(self, project: QgsProject | None):
        self.widget().setProject(project)

    def project(self) -> QgsProject | None:
        return self.widget().project()

    def setMapLayer(self, layer: QgsMapLayer | None, canvas: QgsMapCanvas | None = None):
        self.widget().setMapLayer(layer, canvas)

    def mapLayer(self) -> QgsMapLayer | None:
        return self.widget().mapLayer()
