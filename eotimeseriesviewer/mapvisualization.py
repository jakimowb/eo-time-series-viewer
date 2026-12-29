# -*- coding: utf-8 -*-
"""
/***************************************************************************
                              EO Time Series Viewer
                              -------------------
        begin                : 2015-08-20
        git sha              : $Format:%H$
        copyright            : (C) 2017 by HU-Berlin
        email                : benjamin.jakimow@geo.hu-berlin.de
 ***************************************************************************/

/***************************************************************************
 *                                                                         *
 *   This program is free software; you can redistribute it and/or modify  *
 *   it under the terms of the GNU General Public License as published by  *
 *   the Free Software Foundation; either version 2 of the License, or     *
 *   (at your option) any later version.                                   *
 *                                                                         *
 ***************************************************************************/
"""
import datetime
import enum
import logging
import math
import sys
import time
import traceback
from pathlib import Path
from threading import Lock
from typing import Dict, Iterator, List, Optional, Tuple, Union

import qgis.utils
from qgis.PyQt.QtCore import pyqtSignal, QAbstractListModel, QDateTime, QMimeData, QModelIndex, QPoint, \
    QSignalBlocker, QSize, Qt, QTimer, QUrl
from qgis.PyQt.QtGui import QColor, QDragEnterEvent, QDragMoveEvent, QDropEvent, QIcon, QKeySequence, QMouseEvent, \
    QPainter, QPalette
from qgis.PyQt.QtWidgets import QApplication, QBoxLayout, QDialog, QFrame, QGridLayout, QInputDialog, QLabel, \
    QLineEdit, QMenu, QSizePolicy, QSlider, QSpinBox, QToolBox, QWIDGETSIZE_MAX
from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsExpression, QgsExpressionContext, \
    QgsExpressionContextGenerator, QgsExpressionContextScope, QgsExpressionContextUtils, QgsLayerTree, \
    QgsLayerTreeGroup, QgsLayerTreeLayer, QgsLayerTreeModel, QgsMapLayer, QgsMapLayerProxyModel, \
    QgsMultiBandColorRenderer, QgsPointXY, QgsProcessingFeedback, QgsProject, QgsRasterLayer, QgsRasterRenderer, \
    QgsRectangle, QgsTextFormat, QgsVector, QgsVectorLayer
from qgis.core import QgsLayerTreeNode
from qgis.gui import QgisInterface, QgsDockWidget, QgsExpressionBuilderDialog, QgsLayerTreeMapCanvasBridge, \
    QgsLayerTreeView, QgsLayerTreeViewMenuProvider, QgsMapCanvas, QgsMessageBar, QgsProjectionSelectionWidget

from eotimeseriesviewer import DIR_UI
from eotimeseriesviewer.timeseries.source import TimeSeriesDate
from eotimeseriesviewer.timeseries.timeseries import TimeSeries
from eotimeseriesviewer.utils import copyMapLayerStyle, fixMenuButtons, index_window, layerStyleString, \
    setFontButtonPreviewBackgroundColor, setLayerStyleString
from .dateparser import ImageDateUtils
from .mapcanvas import KEY_LAST_CLICKED, MapCanvas, MapCanvasInfoItem, STYLE_CATEGORIES
from .maplayerproject import EOTimeSeriesViewerProject
from .qgispluginsupport.qps.crosshair.crosshair import CrosshairMapCanvasItem, CrosshairStyle, getCrosshairStyle
from .qgispluginsupport.qps.layerproperties import VectorLayerTools
from .qgispluginsupport.qps.maptools import MapTools
from .qgispluginsupport.qps.utils import loadUi, SignalBlocker, SpatialExtent, SpatialPoint
from .sensors import has_sensor_id, sensorIDFromLayer, SensorInstrument, SensorMockupDataProvider
from .settings.settings import EOTSVSettingsManager

logger = logging.getLogger(__name__)

KEY_LOCKED_LAYER = 'eotsv/locked'
KEY_SENSOR_GROUP = 'eotsv/sensorgroup'


# KEY_SENSOR_LAYER = 'eotsv/sensorlayer'


def equalTextFormats(tf1: QgsTextFormat, tf2: QgsTextFormat) -> True:
    if not (isinstance(tf1, QgsTextFormat) and isinstance(tf2, QgsTextFormat)):
        return False
    return tf1.toMimeData().text() == tf2.toMimeData().text()


class MapViewLayerTreeModel(QgsLayerTreeModel):
    """
    Layer Tree as shown in a MapView
    """

    def __init__(self, rootNode, parent=None):
        super(MapViewLayerTreeModel, self).__init__(rootNode, parent=parent)

    def flags(self, index: QModelIndex):
        # return super().flags(index)
        flags = super().flags(index)
        node = self.index2node(index)
        if isinstance(node, QgsLayerTreeNode) and node.customProperty(KEY_LOCKED_LAYER):
            flags &= ~Qt.ItemFlag.ItemIsDropEnabled
            flags &= ~Qt.ItemFlag.ItemIsDragEnabled

        return flags

    # def supportedDragActions(self):
    #     return super().supportedDragActions()
    #     """
    #     """
    #     return Qt.CopyAction | Qt.MoveAction
    #
    # def supportedDropActions(self) -> Qt.DropActions:
    #     return super().supportedDropActions()
    #     """
    #     """
    #     return Qt.CopyAction | Qt.MoveAction
    #
    # def mimeTypes(self):
    #
    #     mt = super().mimeTypes()
    #     mt.append('text/uri-list')
    #     return mt
    #
    # def mimeData(self, index, parent):
    #     return super().mimeData(index, parent)
    #
    # def canDropMimeData(self, data: QMimeData, action, row: int, column: int, parent: QModelIndex):
    #
    #     parentNode = self.index2node(parent)
    #     if isinstance(parentNode, QgsLayerTreeGroup) and parentNode.customProperty(KEY_LOCKED_LAYER,
    #                                                                                defaultValue=False):
    #         return False
    #
    #     if data.hasUrls():
    #         return True
    #     if 'application/x-vnd.qgis.qgis.uri' in data.formats():
    #         return True
    #     else:
    #         return super().canDropMimeData(data, action, row, column, parent)
    #
    def dropMimeData(self, mimeData: QMimeData, action, row: int, column: int, parentIndex: QModelIndex):

        parentNode = self.index2node(parentIndex)
        if isinstance(parentNode, QgsLayerTreeGroup) and parentNode.customProperty(KEY_LOCKED_LAYER,
                                                                                   defaultValue=False):
            return False

        if not isinstance(mimeData, QMimeData):
            raise TypeError(f'Expected mimeData to be QMimeData, got {type(mimeData).__name__}')

        if not parentIndex.isValid():
            return False

        # if mimeData.hasUrls():
        #     s = ""

        return super().dropMimeData(mimeData, action, row, column, parentIndex)


class MapViewExpressionContextGenerator(QgsExpressionContextGenerator):

    def __init__(self, *args, **kwds):
        super().__init__(*args, **kwds)
        self.mMapView: Optional[MapView] = None

    def setMapView(self, mapView):
        self.mMapView = mapView

    def createExpressionContext(self) -> QgsExpressionContext:
        context = QgsExpressionContext([QgsExpressionContextUtils.projectScope(QgsProject.instance())])

        if False and isinstance(self.mMapView, MapView):
            canvas = self.mMapView.currentMapCanvas()
            context.appendScope(canvas.expressionContextScope())
        # self._context = context
        return context


class MapView(QFrame):
    """
    A MapView defines how a single map canvas visualizes sensor specific EOTS data plus additional vector overlays
    """
    # sigVisibilityChanged = pyqtSignal(bool)
    sigCanvasAppearanceChanged = pyqtSignal()
    sigCrosshairChanged = pyqtSignal()
    sigTitleChanged = pyqtSignal(str)
    sigHighlightChanged = pyqtSignal(bool)
    sigCurrentLayerChanged = pyqtSignal(QgsMapLayer)
    sigShowProfiles = pyqtSignal(SpatialPoint, MapCanvas, str)
    layersRemoved = pyqtSignal()

    def __init__(self, name='Map View', parent=None):
        super(MapView, self).__init__(parent)
        loadUi(DIR_UI / 'mapview.ui', self)
        # self.setupUi(self)

        settings = EOTSVSettingsManager.settings()
        self.mMapBackgroundColor: QColor = settings.mapBackgroundColor
        self.mMapTextFormat: QgsTextFormat = QgsTextFormat(settings.mapTextFormat)
        self.mMapWidget = None

        # self.mLayerStyleInitialized: Dict[str, bool] = dict()

        self.mTimeSeries = None
        self.mSensorLayerList = list()
        self.mCrossHairStyle = CrosshairStyle()
        self.mCrossHairStyle.setVisibility(False)

        m = QMenu(self.btnToggleCrosshair)
        m.addAction(self.actionSetCrosshairStyle)

        self.btnToggleCrosshair.setMenu(m)
        self.btnToggleCrosshair.setDefaultAction(self.actionToggleCrosshairVisibility)
        self.btnToggleCrosshair.setChecked(self.crosshairStyle().mShow)
        self.btnToggleMapViewVisibility.setDefaultAction(self.actionToggleMapViewHidden)

        self.tbName.textChanged.connect(self.onTitleChanged)

        self.actionSetCrosshairStyle.triggered.connect(self.onChangeCrosshairStyle)
        self.actionToggleMapViewHidden.toggled.connect(self.sigCanvasAppearanceChanged)
        self.actionToggleCrosshairVisibility.toggled.connect(self.setCrosshairVisibility)

        self.actionAddMapLayer.triggered.connect(lambda *args: self.onAddMapLayer())
        self.actionAddVectorLayer.triggered.connect(
            lambda *args: self.onAddMapLayer(QgsMapLayerProxyModel.Filter.VectorLayer))
        self.actionAddRasterLayer.triggered.connect(
            lambda *args: self.onAddMapLayer(QgsMapLayerProxyModel.Filter.RasterLayer))
        self.btnAddLayer.setDefaultAction(self.actionAddMapLayer)
        m = QMenu()
        m.addAction(self.actionAddVectorLayer)
        m.addAction(self.actionAddRasterLayer)
        self.btnAddLayer.setMenu(m)

        self.mHighlighted = False
        self.mHighlightTimer = QTimer(self)
        self.mHighlightTimer.setSingleShot(True)
        self.mHighlightTimer.timeout.connect(lambda: self.setHighlighted(False))
        self.btnHighlightMapView.setDefaultAction(self.actionHighlightMapView)
        self.actionHighlightMapView.triggered.connect(lambda: self.setHighlighted(True, timeout=500))

        if not isinstance(self.mLayerTreeView, QgsLayerTreeView):
            raise TypeError('Expected self.mLayerTreeView to be QgsLayerTreeView')

        self.mDummyCanvas = QgsMapCanvas()  # dummy map canvas for dummy layers
        self.mDummyCanvas.setVisible(False)

        self.mLayerTree = QgsLayerTree()
        self.mLayerTree.removedChildren.connect(self.onRemovedChildren)
        self.mLayerTreeMapCanvasBridge = QgsLayerTreeMapCanvasBridge(self.mLayerTree, self.mDummyCanvas)

        # self.mLayerTreeModel = QgsLayerTreeModel(self.mLayerTree)
        self.mLayerTreeModel = MapViewLayerTreeModel(self.mLayerTree)

        flags = QgsLayerTreeModel.Flag
        self.mLayerTreeModel.setFlags(
            flags.AllowNodeChangeVisibility | flags.AllowNodeRename | flags.AllowNodeReorder
        )

        self.mLayerTreeSensorNode: Optional[QgsLayerTreeGroup] = None
        self._createSensorNode()
        self.mLayerTreeView: QgsLayerTreeView
        self.mLayerTreeView.setModel(self.mLayerTreeModel)
        self.mLayerTreeView.currentLayerChanged.connect(self.sigCurrentLayerChanged.emit)
        self.mMapLayerTreeViewMenuProvider = MapViewLayerTreeViewMenuProvider(self, self.mLayerTreeView,
                                                                              self.mDummyCanvas)

        # register some actions that interact with other GUI elements
        # self.mMapLayerTreeViewMenuProvider.actionAddEOTSVSpectralProfiles.triggered.connect(self.addSpectralProfileLayer)
        # self.mMapLayerTreeViewMenuProvider.actionAddEOTSVTemporalProfiles.triggered.connect(self.addTemporalProfileLayer)

        self.mLayerTreeView.setMenuProvider(self.mMapLayerTreeViewMenuProvider)
        self.mLayerTreeView.currentLayerChanged.connect(self.setCurrentLayer)
        self.mLayerTree.removedChildren.connect(self.onChildNodesRemoved)

        self.mIsVisible = True
        self.setTitle(name)
        self.tbInfoExpression: QLineEdit
        self.mDefaultInfoExpressionToolTip: str = self.tbInfoExpression.toolTip()

        self.tbInfoExpression.textChanged.connect(self.onMapInfoExpressionChanged)
        self.btnShowInfoExpression.setDefaultAction(self.optionShowInfoExpression)
        self.optionShowInfoExpression.toggled.connect(self.tbInfoExpression.setEnabled)
        self.optionShowInfoExpression.toggled.connect(self.actionSetInfoExpression.setEnabled)
        self.btnSetInfoExpression.setDefaultAction(self.actionSetInfoExpression)
        self.actionSetInfoExpression.triggered.connect(self.onSetInfoExpression)

        self._fakeLyr: QgsVectorLayer = QgsVectorLayer("point?crs=epsg:4326", "Scratch point layer", "memory")

        # self.tbInfoExpression.setLayer(self.mLyr)

        # self.mExpressionContextGenerator = MapViewExpressionContextGenerator()
        # self.mExpressionContextGenerator.setMapView(self)

        self.tbInfoExpression.setEnabled(self.optionShowInfoExpression.isChecked())

        # self.tbInfoExpression.registerExpressionContextGenerator(self.mExpressionContextGenerator)
        self.optionShowInfoExpression.toggled.connect(self.sigCanvasAppearanceChanged)
        # self.tbInfoExpression.expressionChanged.connect(self.sigCanvasAppearanceChanged)
        for action in m.actions():
            action.toggled.connect(self.sigCanvasAppearanceChanged)

        fixMenuButtons(self)

    def setInfoExpressionError(self, error: str):

        if error in ['', None]:
            self.tbInfoExpression.setStyleSheet('')
            self.tbInfoExpression.setToolTip(self.mDefaultInfoExpressionToolTip)
        else:

            self.tbInfoExpression.setStyleSheet('QLineEdit#tbInfoExpression{color:red; border: 2px solid red;}')
            self.tbInfoExpression.setToolTip(f'<span style="color:red">{error}</span>')

    def onMapInfoExpressionChanged(self, text: str):

        self.sigCanvasAppearanceChanged.emit()
        # s = ""

    def onSetInfoExpression(self, *args):

        context = QgsExpressionContext(QgsExpressionContextUtils.globalProjectLayerScopes(self._fakeLyr))
        c = self.currentMapCanvas()
        if isinstance(c, MapCanvas):
            context.appendScope(QgsExpressionContextScope(c.expressionContextScope()))
        expression = self.tbInfoExpression.text()
        # taken from qgsfeaturefilterwidget.cpp : void QgsFeatureFilterWidget::filterExpressionBuilder()
        dlg = QgsExpressionBuilderDialog(self._fakeLyr, expression,
                                         self,
                                         'generic', context)
        dlg.setWindowTitle('Expression Based Filter')
        # myDa = QgsDistanceArea()
        # myDa.setSourceCrs(self.mLayer.crs(), QgsProject.instance().transformContext())
        # myDa.setEllipsoid(QgsProject.instance().ellipsoid())
        # dlg.setGeomCalculator(myDa)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.tbInfoExpression.setText(dlg.expressionText())

    def __iter__(self) -> Iterator[TimeSeriesDate]:
        return iter(self.mapCanvases())

    MKeyName = 'name'
    MKeyTextFormat = 'text_format'
    MKeyTextExpression = 'text_expression'
    MKeyBGColor = 'map_background_color'
    MKeyIsVisible = 'visible'
    MKeySensorStyle = 'sensor_styles'

    def asMap(self) -> dict:

        sensor_styles = dict()

        for lyr in self.sensorProxyLayers():
            sid = lyr.source()

            categories = QgsMapLayer.StyleCategory.Symbology
            if lyr.customProperty(SensorInstrument.PROPERTY_KEY_STYLE_INITIALIZED, defaultValue=False):
                categories = categories | QgsMapLayer.StyleCategory.Rendering

            sensor_styles[sid] = {
                'xml': layerStyleString(lyr, categories=categories),
                'initialized': lyr.customProperty(SensorInstrument.PROPERTY_KEY_STYLE_INITIALIZED)
            }

        d = {self.MKeyName: self.name(),
             self.MKeyTextFormat: self.mapTextFormat().toMimeData().text(),
             self.MKeyBGColor: self.mapBackgroundColor().name(),
             self.MKeyIsVisible: self.isVisible(),
             self.MKeyTextExpression: self.mapInfoExpression(),
             self.MKeySensorStyle: sensor_styles,
             }

        return d

    def fromMap(self, data: dict):

        if name := data.get(self.MKeyName):
            self.setName(name)

        if bg := data.get(self.MKeyBGColor):
            self.setMapBackgroundColor(QColor(bg))

        if expr := data.get(self.MKeyTextExpression):
            self.setMapInfoExpression(expr)

        if fmt := data.get(self.MKeyTextFormat):
            md = QMimeData()
            md.setText(fmt)
            textFormat, success = QgsTextFormat.fromMimeData(md)
            if success:
                self.setMapTextFormat(textFormat)

        if b := data.get(self.MKeyIsVisible):
            self.setVisibility(b)

        if sensor_styles := data.get(self.MKeySensorStyle):

            for sid, style_dict in sensor_styles.items():
                lyr = self.sensorProxyLayer(sid)
                if isinstance(lyr, QgsRasterLayer):
                    if styleXml := style_dict.get('xml', None):
                        setLayerStyleString(lyr, styleXml,
                                            categories=STYLE_CATEGORIES)

                    # the style (render settings etc.) was initialized on a map canvas
                    # if not, it will be stretched to the first map canvas
                    is_initialized = style_dict.get('initialized', False) is True
                    lyr.setCustomProperty(SensorInstrument.PROPERTY_KEY_STYLE_INITIALIZED, is_initialized)

    def setName(self, name: str):
        self.setTitle(name)

    def name(self) -> str:
        return self.title()

    def setMapInfoExpression(self, expression: str):
        self.tbInfoExpression.setText(expression)

    def mapInfoExpression(self) -> str:

        return f'{self.tbInfoExpression.text()}'.strip()

    def setMapTextFormat(self, textformat: QgsTextFormat) -> QgsTextFormat:
        if not equalTextFormats(self.mapTextFormat(), textformat):
            self.mMapTextFormat = textformat
            self.sigCanvasAppearanceChanged.emit()
        return self.mapTextFormat()

    def mapTextFormat(self) -> QgsTextFormat:
        return self.mMapTextFormat

    def mapBackgroundColor(self) -> QColor:
        """
        Returns the map background color
        :return: QColor
        """
        return self.mMapBackgroundColor

    def setMapBackgroundColor(self, color: QColor) -> QColor:
        """
        Sets the map background color
        :param color: QColor
        :return: QColor
        """
        if self.mMapBackgroundColor != color:
            self.mMapBackgroundColor = color
            self.sigCanvasAppearanceChanged.emit()
        return self.mMapBackgroundColor

    def onRemovedChildren(self, *args, **kwargs):
        self.layersRemoved.emit()

    def onAddMapLayer(self, filter: QgsMapLayerProxyModel.Filter = QgsMapLayerProxyModel.Filter.All):
        """
        Slot that opens a SelectMapLayersDialog for any kind of layer
        """
        from .qgispluginsupport.qps.utils import SelectMapLayersDialog
        d = SelectMapLayersDialog()

        if filter == QgsMapLayerProxyModel.Filter.All:
            title = 'Select Layer'
            text = 'Layer'
        elif filter == QgsMapLayerProxyModel.Filter.RasterLayer:
            title = 'Select Raster Layer'
            text = 'Raster'
        elif filter == QgsMapLayerProxyModel.Filter.VectorLayer:
            title = 'Select Vector Layer'
            text = 'Vector'
        else:
            text = title = ''
        d.setWindowTitle(title)
        d.addLayerDescription(text, filter)
        if d.exec() == QDialog.DialogCode.Accepted:
            for lyr in d.mapLayers():
                self.addLayer(lyr)

    def setCurrentLayer(self, layer: Optional[QgsMapLayer]):
        """
        Sets the QgsMapCanvas.currentLayer() that is used by some QgsMapTools
        :param layer: QgsMapLayer | None
        :return:
        """
        if layer in self.layers():
            self.mLayerTreeView.setCurrentLayer(layer)
        else:
            self.mLayerTreeView.setCurrentLayer(None)

        for c in self.mapCanvases():
            if layer in c.layers():
                c.setCurrentLayer(layer)
            else:
                c.setCurrentLayer(None)
        return True

    def addSpectralProfileLayers(self):
        """Adds the EOTSV Spectral Profile Layers"""
        from eotimeseriesviewer.main import EOTimeSeriesViewer
        tsv = EOTimeSeriesViewer.instance()
        if isinstance(tsv, EOTimeSeriesViewer):
            for lyr in tsv.spectralLibraries():
                if lyr not in self.layers():
                    self.addLayer(lyr)

    def addTemporalProfileLayer(self):
        """Adds the EOTSV Temporal Profile Layer"""
        from eotimeseriesviewer.main import EOTimeSeriesViewer
        tsv = EOTimeSeriesViewer.instance()
        if isinstance(tsv, EOTimeSeriesViewer):
            lyr = tsv.temporalProfileLayer()
            if lyr not in self.layers():
                self.addLayer(lyr)

    def addLayer(self, layer: QgsMapLayer):
        """
        Add a QgsMapLayer to the MapView layer tree
        :param layer: QgsMapLayer
        """
        if isinstance(layer, QgsVectorLayer):
            self.mLayerTree.insertLayer(0, layer)
        else:
            self.mLayerTree.addLayer(layer)

    def _createSensorNode(self):
        self.mLayerTreeSensorNode = QgsLayerTreeGroup(name='Raster Time Series', checked=True)
        self.mLayerTreeSensorNode.setCustomProperty(KEY_LOCKED_LAYER, True)
        self.mLayerTreeSensorNode.setCustomProperty(KEY_SENSOR_GROUP, True)
        self.mLayerTree.addChildNode(self.mLayerTreeSensorNode)

    def _containsSensorNode(self, root: QgsLayerTreeGroup) -> bool:
        if not isinstance(root, QgsLayerTreeGroup):
            raise TypeError(f'Expected root to be QgsLayerTreeGroup, got {type(root).__name__}')
        if root.customProperty(KEY_SENSOR_GROUP) in [True, 'true']:
            return True
        for grp in root.findGroups():
            if self._containsSensorNode(grp):
                return True
        return False

    def onChildNodesRemoved(self, node, idxFrom, idxTo):
        if not self._containsSensorNode(self.mLayerTreeModel.rootGroup()):
            self._createSensorNode()

    def onChangeCrosshairStyle(self):

        canvases = self.mapCanvases()
        if len(canvases) > 0:
            mapCanvas = canvases[0]
        else:
            mapCanvas = None

        style = getCrosshairStyle(parent=self, crosshairStyle=self.crosshairStyle(), mapCanvas=mapCanvas)
        if isinstance(style, CrosshairStyle):
            self.setCrosshairStyle(style)

    def setVisibility(self, b: bool):
        """
        Sets the map view visibility
        :param b: bool
        """
        if not isinstance(b, bool):
            raise TypeError(f'Expected b to be bool, got {type(b).__name__}')

        changed = False

        if self.actionToggleMapViewHidden.isChecked() == b:
            self.actionToggleMapViewHidden.setChecked(not b)

        if changed:
            self.sigCanvasAppearanceChanged.emit()

    def isVisible(self) -> bool:
        """
        Returns the map view visibility
        :return: bool
        """
        return not self.actionToggleMapViewHidden.isChecked()

    def mapWidget(self):
        return self.mMapWidget

    def mapCanvases(self) -> List[MapCanvas]:
        """
        Returns the MapCanvases related to this map view. Requires that this mapview was added to a MapWidget
        :return: [list-of-MapCanvases]
        """

        if isinstance(self.mMapWidget, MapWidget):
            return self.mMapWidget.mapViewCanvases(self)
        else:
            return []

    def onTitleChanged(self, *args):

        self.setWindowTitle('Map View "{}"'.format(self.title()))
        self.sigTitleChanged.emit(self.title())
        self.sigCanvasAppearanceChanged.emit()

    def setMapWidget(self, w):
        if isinstance(w, MapWidget):
            self.mMapWidget = w
        else:
            self.mMapWidget = None

    def setTimeSeries(self, timeSeries: TimeSeries):
        """
        Conntects the MapView with a TimeSeries.
        :param timeSeries: TimeSeries
        """
        if not isinstance(timeSeries, TimeSeries):
            raise TypeError(f'Expected timeSeries to be TimeSeries, got {type(timeSeries).__name__}')
        if self.mTimeSeries == timeSeries:
            return

        for s in self.sensors():
            self.removeSensor(s)

        self.mTimeSeries = timeSeries
        self.mTimeSeries.sigSensorAdded.connect(self.addSensor)
        self.mTimeSeries.sigSensorRemoved.connect(self.removeSensor)
        for s in timeSeries.sensors():
            self.addSensor(s)

    def timeSeries(self) -> TimeSeries:
        """
        Returns the TimeSeries this mapview is connected with
        :return: TimeSeries
        """
        return self.mTimeSeries

    def setTitle(self, title: str):
        """
        Sets the widget title
        :param title: str
        """
        old = self.title()
        if old != title:
            self.tbName.setText(title)

    def visibleLayers(self) -> List[QgsMapLayer]:
        """
        Returns the visible layers, including proxy layer for time-series data
        :return: [list-of-QgsMapLayers]
        """
        return [layer for layer in self.mLayerTree.checkedLayers() if isinstance(layer, QgsMapLayer)]

    def layers(self) -> List[QgsMapLayer]:
        """
        Returns all layers, including invisible or proxy layers for time-series data
        :return: [list-of-QgsMapLayers]
        """
        nodes = self.mLayerTree.findLayers()
        return [n.layer() for n in nodes if isinstance(n.layer(), QgsMapLayer)]

    def layerTree(self) -> QgsLayerTree:
        return self.mLayerTree

    def layerTreeView(self) -> QgsLayerTreeView:
        return self.mLayerTreeView

    def title(self, maskNewLines=True) -> str:
        """
        Returns the MapView title
        :return: str
        """
        if maskNewLines:
            return self.tbName.text().replace('\\n', ' ').strip()
        else:
            return self.tbName.text().strip()

    def setCrosshairStyle(self, crosshairStyle: CrosshairStyle) -> CrosshairStyle:
        """
        Seths the CrosshairStyle of this MapView
        :param crosshairStyle: CrosshairStyle
        """

        if self.mCrossHairStyle != crosshairStyle:
            self.mCrossHairStyle = crosshairStyle
            self.sigCrosshairChanged.emit()

        return self.mCrossHairStyle

    def setHighlighted(self, b=True, timeout: int = 1000):
        """Highlight the shared canvas frame for timeout milliseconds, or indefinitely if timeout <= 0."""
        self.mHighlightTimer.stop()
        if self.mHighlighted != b:
            self.mHighlighted = b
            self.sigHighlightChanged.emit(b)
        if b and timeout > 0:
            self.mHighlightTimer.start(timeout)

    def isHighlighted(self) -> bool:
        return self.mHighlighted

    def currentMapCanvas(self) -> Optional[MapCanvas]:
        """
        Returns the MapCanvas that was clicked / used last
        :return: MapCanvas
        """
        if not isinstance(self.mMapWidget, MapWidget):
            return None
        canvases = sorted(self.mMapWidget.mapViewCanvases(self),
                          key=lambda c: c.property(KEY_LAST_CLICKED))
        if len(canvases) == 0:
            return None
        else:
            return canvases[-1]

    def currentLayer(self) -> QgsMapLayer:
        """
        Returns the current map layer, i.e. that selected in the map layer tree view.
        If this is a proxy layer, the MapView will try to return a "real" layer from a MapCanvas


        :return: QgsMapLayer
        """
        cl = self.mLayerTreeView.currentLayer()
        if sid := sensorIDFromLayer(cl):
            canvases = [c for c in self.mapCanvases()
                        if isinstance(c.tsd(), TimeSeriesDate) and c.tsd().sensor().id() == sid]
            canvases = sorted(canvases, key=lambda c: c is not self.currentMapCanvas())
            for c in canvases:
                for lyr in c.layers():
                    if has_sensor_id(lyr):
                        return lyr
        return cl

    def crosshairStyle(self) -> CrosshairStyle:
        """
        Returns the CrosshairStyle
        :return: CrosshairStyle
        """
        return self.mCrossHairStyle

    def setCrosshairVisibility(self, b: bool):
        """
        Enables / diables the map canvas crosshair.
        :param b: bool
        """
        if b != self.actionToggleCrosshairVisibility.isChecked():
            self.actionToggleCrosshairVisibility.setChecked(b)
        else:
            self.mCrossHairStyle.setVisibility(b)
            self.sigCrosshairChanged.emit()

    def sensorProxyLayers(self) -> List[QgsRasterLayer]:
        layers = [n.layer() for n in self.mLayerTreeSensorNode.findLayers()]
        layers = [lyr for lyr in layers if
                  isinstance(lyr, QgsRasterLayer) and isinstance(lyr.dataProvider(), SensorMockupDataProvider)]
        for lyr in layers:
            if not lyr.customProperty(SensorInstrument.PROPERTY_KEY):
                raise ValueError('Layer has no sensor property')
        return layers

    def sensorProxyLayer(self, sensor: Union[SensorInstrument, str]) -> Optional[QgsRasterLayer]:
        """
        Returns the proxy layer related to a SensorInstrument
        :param sensor: SensorInstrument
        :return: SensorLayer
        """
        if isinstance(sensor, SensorInstrument):
            sensor = sensor.id()
        for lyr in self.sensorProxyLayers():
            if lyr.customProperty(SensorInstrument.PROPERTY_KEY) == sensor:
                return lyr
        return None

    def sensorLayers(self, sensor_id: Optional[str] = None) -> List[QgsRasterLayer]:
        """
        :param sensor_id:
        :return:
        """
        layers = []
        for c in self.mapCanvases():
            layers.extend([lyr for lyr in c.layers() if has_sensor_id(lyr)])
        if sensor_id:
            layers = [lyr for lyr in layers if lyr.customProperty(SensorInstrument.PROPERTY_KEY) == sensor_id]
        return layers

    def sensors(self) -> List[SensorInstrument]:
        """
        Returns a list of SensorsInstruments
        :return: [list-of-SensorInstruments]
        """
        return [t[0] for t in self.mSensorLayerList]

    def addSensor(self, sensor: SensorInstrument):
        """
        Adds a SensorInstrument to be shown in this MapView. Each sensor will be represented as a Raster Layer in the
        Layer Tree Model.
        :param sensor: SensorInstrument
        """
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        if sensor not in self.sensors():
            sensor.sigNameChanged.connect(self.sigCanvasAppearanceChanged)

            masterLayer: QgsRasterLayer = sensor.proxyRasterLayer()
            # if not (isinstance(masterLayer, QgsRasterLayer) and masterLayer.isValid()):
            #     s = ""
            if not isinstance(masterLayer, QgsRasterLayer):
                raise TypeError(f'Expected masterLayer to be QgsRasterLayer, got {type(masterLayer).__name__}')
            if not masterLayer.isValid():
                raise ValueError('Expected a valid master raster layer')
            if not isinstance(masterLayer.renderer(), QgsRasterRenderer):
                raise TypeError('Expected masterLayer.renderer() to be QgsRasterRenderer')

            self.mSensorLayerList.append((sensor, masterLayer))
            masterLayer.styleChanged.connect(lambda *args, v=self, layer=masterLayer: self.onMasterStyleChanged(layer))
            masterLayer.nameChanged.connect(self.onMasterLyrNameChanged)
            layerTreeLayer: QgsLayerTreeLayer = self.mLayerTreeSensorNode.addLayer(masterLayer)
            layerTreeLayer.setCustomProperty(KEY_LOCKED_LAYER, True)
            # layerTreeLayer.setCustomProperty(KEY_SENSOR_LAYER, True)

            dummyLayers = self.mDummyCanvas.layers() + [masterLayer]
            self.mDummyCanvas.setLayers(dummyLayers)

            # self.mLayerStyleInitialized[sensor.id()] = False

    def onMasterLyrNameChanged(self, *args):
        # lyr = self.sender()
        pass
        # newname = lyr.name()
        # ltn = self.mLayerTreeSensorNode.findLayer(lyr)
        # print(ltn.name())

    def onMasterStyleChanged(self, masterLayer: QgsRasterLayer):

        if not has_sensor_id(masterLayer):
            raise ValueError('Master layer has no sensor ID')
        sid = sensorIDFromLayer(masterLayer)

        if isinstance(sid, str):

            styleXml = layerStyleString(masterLayer,
                                        categories=STYLE_CATEGORIES)
            for lyr in self.sensorLayers(sid):
                copyMapLayerStyle(styleXml, lyr)

            # for c in self.sensorCanvases(sid):
            #    c.addToRefreshPipeLine(MapCanvas.Command.RefreshRenderer)

            # self.mLayerStyleInitialized[sid] = True

    def sensorCanvases(self, sensor: Union[str, SensorInstrument]) -> List[MapCanvas]:
        """
        Returns the MapCanvases that show a layer with data for the given ``sensor``
        :param sensor: SensorInstrument
        :return:
        """
        if isinstance(sensor, SensorInstrument):
            sensor = sensor.id()
        return [c for c in self.mapCanvases() if isinstance(c, MapCanvas)
                if isinstance(c.tsd(), TimeSeriesDate) and c.tsd().sensor().id() == sensor]

    def sensorLayer(self, sensor: SensorInstrument):
        """
        Returns the QgsRasterLayer that is used as proxy to specify the QgsRasterRenderer for a sensor
        :param sensor: SensorInstrument
        :return: QgsRasterLayer
        """
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        for t in self.mSensorLayerList:
            s, layer = t
            if not isinstance(s, SensorInstrument):
                raise TypeError(f'Expected s to be SensorInstrument, got {type(s).__name__}')
            if not isinstance(layer, QgsRasterLayer):
                raise TypeError(f'Expected layer to be QgsRasterLayer, got {type(layer).__name__}')
            if s == sensor:
                return layer
        raise Exception('Sensor "{}" not registered to MapView "{}"'.format(sensor.name(), self.title()))

    def removeSensor(self, sensor: SensorInstrument):
        """
        Removes a sensor from this map view
        :param sensor:
        :return:
        """
        # if sensor in self.mLayerStyleInitialized.keys():
        #    self.mLayerStyleInitialized.pop(sensor)

        toRemove = []
        for t in self.mSensorLayerList:
            if t[0] == sensor:
                toRemove.append(t)

        for t in toRemove:
            sensor, sensorLayer = t
            sensorLayer.setDataSource('', '', 'gdal')
            self.mLayerTree.removeLayer(sensorLayer)
            self.mLayerTreeSensorNode.removeLayer(sensorLayer)
            self.mLayerTreeMapCanvasBridge.setCanvasLayers()
            self.mSensorLayerList.remove(t)

    def hasSensor(self, sensor: SensorInstrument) -> bool:
        """
        :param sensor:
        :return:
        """
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        return sensor in self.sensors()


class MapViewLayerTreeViewMenuProvider(QgsLayerTreeViewMenuProvider):

    def __init__(self, mapView, view: QgsLayerTreeView, canvas: QgsMapCanvas):
        super(MapViewLayerTreeViewMenuProvider, self).__init__()
        if not isinstance(view, QgsLayerTreeView):
            raise TypeError(f'Expected view to be QgsLayerTreeView, got {type(view).__name__}')
        if not isinstance(canvas, QgsMapCanvas):
            raise TypeError(f'Expected canvas to be QgsMapCanvas, got {type(canvas).__name__}')
        self.mLayerTreeView: QgsLayerTreeView = view
        self.mDummyCanvas: QgsMapCanvas = canvas
        # self.mDefActions = QgsLayerTreeViewDefaultActions(self.mLayerTreeView)
        self.mMapView: MapView = mapView
        # self.actionAddGroup = self.mDefActions.actionAddGroup()
        # self.actionRename = self.mDefActions.actionRenameGroupOrLayer()
        # self.actionRemove = self.mDefActions.actionRemoveGroupOrLayer()
        # self.actionZoomToLayer = self.mDefActions.actionZoomToGroup(self.mDummyCanvas)
        # self.actionCheckAndAllChildren = self.mDefActions.actionCheckAndAllChildren()
        # self.actionShowFeatureCount = self.mDefActions.actionShowFeatureCount()
        # self.actionZoomToLayer = self.mDefActions.actionZoomToLayer(self.mDummyCanvas)
        # self.actionZoomToSelected = self.mDefActions.actionZoomToSelection(self.mDummyCanvas)
        # self.actionZoomToGroup = self.mDefActions.actionZoomToGroup(self.mDummyCanvas)
        # self.actionAddEOTSVSpectralProfiles = QAction('Add Spectral Profile Layer')
        # self.actionAddEOTSVTemporalProfiles = QAction('Add Temporal Profile Layer')

    def mapView(self) -> MapView:
        return self.mMapView

    def layerTreeView(self) -> QgsLayerTreeView:
        return self.mLayerTreeView

    def layerTree(self) -> QgsLayerTree:
        return self.layerTreeModel().rootGroup()

    def layerTreeModel(self) -> QgsLayerTreeModel:
        return self.layerTreeView().layerTreeModel()

    def onRemoveLayers(self):
        selected = self.layerTreeView().selectedLayers()
        for lyr in selected:
            if not has_sensor_id(lyr):
                mv = self.mapView()
                mv.layerTree().removeLayer(lyr)

    def onSetCanvasCRS(self):
        # s = ""
        # lyr = self.layerTreeView()
        pass

    def onZoomToLayer(self, layer: QgsMapLayer):
        extent = SpatialExtent.fromLayer(layer)
        if isinstance(extent, SpatialExtent):
            extent = extent.toCrs(self.mapView().mapWidget().crs())
            self.mapView().mapWidget().setSpatialExtent(extent)

    def onZoomActualSize(self):
        current = self.mapView().currentLayer()
        if isinstance(current, QgsRasterLayer):
            # s = ""
            pass

    def onStretchToExtent(self):

        canvas = self.mapView().currentMapCanvas()
        if not isinstance(canvas, MapCanvas):
            return

        current = self.mapView().currentLayer()
        csid = sensorIDFromLayer(current)
        if csid:
            for lyr in canvas.layers():
                sid = sensorIDFromLayer(lyr)
                if sid == csid:
                    b = canvas.stretchToExtent(layer=lyr)
                    if not b:
                        # s = ""
                        pass
                    break

        elif isinstance(current, QgsRasterLayer):
            canvas.stretchToExtent(layer=current)

    def createContextMenu(self) -> QMenu:

        # model = self.layerTreeModel()
        # ltree = self.layerTree()
        view: QgsLayerTreeView = self.layerTreeView()
        # currentGroup = view.currentGroupNode()
        currentLayer = view.currentLayer()
        currentIndex = view.currentIndex()

        # currentCanvas = self.mapView().currentMapCanvas()
        # isSensorGroup = isinstance(currentGroup, QgsLayerTreeGroup) and currentGroup.customProperty(
        #     KEY_SENSOR_GROUP) in [True, 'true']
        isSensorLayer = isinstance(sensorIDFromLayer(currentLayer), str)
        mv: MapView = self.mapView()
        mw: MapWidget = mv.mapWidget()
        mw.setCurrentMapView(mv)
        if isSensorLayer:
            # the current layer is an "empty" proxy layer. use one from a visible map canvas instead
            pass

        from eotimeseriesviewer.main import EOTimeSeriesViewer
        eotsv = EOTimeSeriesViewer.instance()
        if not isinstance(eotsv, EOTimeSeriesViewer):
            return
        menu = QMenu(view)
        if not isinstance(mw, MapWidget):
            raise TypeError(f'Expected mw to be MapWidget, got {type(mw).__name__}')
        if isinstance(currentLayer, QgsMapLayer):
            a = menu.addAction('Rename')
            a.triggered.connect(lambda *args, cidx=currentIndex: view.edit(cidx))
            menu.addSeparator()

            # zoom to layer
            menu.addAction(eotsv.actionZoomToLayer())

            # rename layer
            #

            # zoom to native resolution
            # in this case not using a map tool but the current layer
            ref = eotsv.actionZoomActualSize()
            a = menu.addAction(ref.text())
            a.setIcon(ref.icon())
            a.triggered.connect(self.onZoomActualSize)

            if isinstance(currentLayer, QgsRasterLayer):
                a = menu.addAction('&Stretch Using Current Extent')
                a.triggered.connect(self.onStretchToExtent)

            # ----
            menu.addSeparator()
            a = menu.addAction('Add Spectral Library Layer')
            a.triggered.connect(self.mapView().addSpectralProfileLayers)

            a = menu.addAction('Add Temporal Profile Layer')
            a.triggered.connect(self.mapView().addTemporalProfileLayer)

            # ----
            menu.addSeparator()
            # duplicate layer
            # remove layer

            a = menu.addAction('Remove layer')
            a.setToolTip('Remove layer(s)')
            a.triggered.connect(self.onRemoveLayers)

            menu.addSeparator()
            if isinstance(currentLayer, QgsVectorLayer):
                menu.addAction(eotsv.actionOpenTable())
                menu.addAction(eotsv.actionToggleEditing())

            menu.addSeparator()
            # ----------
            # set CRS
            action = menu.addAction('Set layer CRS to map canvas')
            action.triggered.connect(self.onSetCanvasCRS)

            # ----
            # Export...
            # ------
            menu.addSeparator()

            # Styles...
            menu.addAction(eotsv.actionCopyLayerStyle())
            menu.addAction(eotsv.actionPasteLayerStyle())

            # Properties
            menu.addSeparator()
            menu.addAction(eotsv.actionLayerProperties())

        menu.addSeparator()
        return menu

    def vectorLayerTools(self) -> VectorLayerTools:

        from eotimeseriesviewer.main import EOTimeSeriesViewer
        return EOTimeSeriesViewer.instance().mVectorLayerTools

    def showAttributeTable(self, lyr: QgsVectorLayer):

        from eotimeseriesviewer.main import EOTimeSeriesViewer
        tsv = EOTimeSeriesViewer.instance()
        if isinstance(tsv, EOTimeSeriesViewer):
            tsv.showAttributeTable(lyr)
        # s = ""

    def onSetLayerProperties(self, lyr: QgsRasterLayer, canvas: QgsMapCanvas):
        if isinstance(canvas, MapCanvas):
            canvas.onSetLayerProperties(lyr)


class MapViewListModel(QAbstractListModel):
    """
    A model to store a list of map views.

    """
    sigMapViewsAdded = pyqtSignal(list)
    sigMapViewsRemoved = pyqtSignal(list)

    def __init__(self, parent=None):
        super(MapViewListModel, self).__init__(parent)
        self.mMapViewList = []

    def addMapView(self, mapView):
        i = len(self.mMapViewList)
        self.insertMapView(i, mapView)

    def insertMapView(self, i, mapView):
        self.insertMapViews(i, [mapView])

    def insertMapViews(self, i, mapViews):
        if not isinstance(mapViews, list):
            raise TypeError(f'Expected mapViews to be list, got {type(mapViews).__name__}')
        if not 0 <= i <= len(self.mMapViewList):
            raise IndexError('Map view insertion index out of range')

        self.beginInsertRows(QModelIndex(), i, i + len(mapViews) - 1)

        for j in range(len(mapViews)):
            mapView = mapViews[j]
            if not isinstance(mapView, MapView):
                raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
            mapView.sigTitleChanged.connect(
                lambda: self.doRefresh([mapView])
            )
            self.mMapViewList.insert(i + j, mapView)
        self.endInsertRows()
        self.sigMapViewsAdded.emit(mapViews)

    def doRefresh(self, mapViews: List[MapView]):
        for mapView in mapViews:
            idx = self.mapView2idx(mapView)
            self.dataChanged.emit(idx, idx)

    def removeMapView(self, mapView: MapView):
        self.removeMapViews([mapView])

    def removeMapViews(self, mapViews: List[MapView]):
        if not isinstance(mapViews, list):
            raise TypeError(f'Expected mapViews to be list, got {type(mapViews).__name__}')
        for mv in mapViews:
            if mv not in self.mMapViewList:
                raise ValueError('Unknown map view')
            idx = self.mapView2idx(mv)
            self.beginRemoveRows(idx.parent(), idx.row(), idx.row())
            self.mMapViewList.remove(mv)
            self.endRemoveRows()
        self.sigMapViewsRemoved.emit(mapViews)

    def rowCount(self, parent=None, *args, **kwargs):
        return len(self.mMapViewList)

    def columnCount(self, QModelIndex_parent=None, *args, **kwargs):
        return 1

    def idx2MapView(self, index):
        if isinstance(index, QModelIndex):
            if index.isValid():
                index = index.row()
            else:
                return None
        if not 0 <= index < len(self.mMapViewList):
            raise IndexError('Map view index out of range')
        return self.mMapViewList[index]

    def mapView2idx(self, mapView):
        if not isinstance(mapView, MapView):
            raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
        row = self.mMapViewList.index(mapView)
        return self.createIndex(row, 0, mapView)

    def __len__(self):
        return len(self.mMapViewList)

    def __iter__(self):
        return iter(self.mMapViewList)

    def __getitem__(self, slice):
        return self.mMapViewList[slice]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None

        if (index.row() >= len(self.mMapViewList)) or (index.row() < 0):
            return None

        mapView = self.idx2MapView(index)
        if not isinstance(mapView, MapView):
            raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')

        value = None

        if role == Qt.ItemDataRole.DisplayRole:
            value = '{} {}'.format(index.row() + 1, mapView.title())
        # if role == Qt.DecorationRole:
        # value = classInfo.icon(QSize(20,20))
        if role == Qt.ItemDataRole.UserRole:
            value = mapView
        return value


def closest_index(tsd_target: TimeSeriesDate, tsds: List[TimeSeriesDate]) -> Optional[int]:
    """
    Returns the index of the TimeSeriesDate closest to a target date
    :param tsd_target:
    :type tsd_target:
    :param tsds:
    :type tsds:
    :return:
    :rtype:
    """
    if len(tsds) == 0:
        return None
    if tsd_target in tsds:
        return tsds.index(tsd_target)
    else:
        for i, tsd2 in enumerate(tsds):
            if tsd2 < tsd_target:
                continue
            else:
                break
        return i


class MapViewTitleVisibility(enum.Enum):
    Always = 'always'
    Multiple = 'multiple'
    Never = 'never'


class MapViewTitlePosition(enum.Enum):
    Left = 'left'
    Top = 'top'


class MapViewTitleLabel(QLabel):
    """Interactive title that leaves the available length to the canvas layout."""

    sigTitleDragged = pyqtSignal(MapView, QPoint, bool)

    def __init__(self, view: MapView, parent: QFrame):
        super().__init__(parent)
        self.view = view
        self._pressPosition: Optional[QPoint] = None
        self._dragging = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setTextFormat(Qt.TextFormat.PlainText)
        font = self.font()
        font.setBold(True)
        self.setFont(font)
        self.setVertical(True)
        self.setText(view.title())
        self.setToolTip(view.title())
        view.sigTitleChanged.connect(self.setText)
        view.sigTitleChanged.connect(self.setToolTip)

    def setVertical(self, vertical: bool):
        self.vertical = vertical
        fixed, ignored = QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Ignored
        self.setSizePolicy(fixed if vertical else ignored, ignored if vertical else fixed)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        thickness = self.fontMetrics().height() + 8
        return QSize(thickness, 0) if self.vertical else QSize(0, thickness)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().brush(QPalette.ColorRole.AlternateBase))
        painter.setPen(self.palette().color(QPalette.ColorRole.Text))
        width, height = self.width(), self.height()
        if self.vertical:
            painter.translate(0, height)
            painter.rotate(-90)
            width, height = height, width
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, max(0, width - 8))
        painter.drawText(0, 0, width, height, Qt.AlignmentFlag.AlignCenter, text)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressPosition = event.globalPosition().toPoint()
            self._dragging = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.view.mapWidget().setCurrentMapView(self.view)
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pressPosition is not None:
            self._dragTitle(event.globalPosition().toPoint(), finished=False)
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._pressPosition is not None:
            self._dragTitle(event.globalPosition().toPoint(), finished=True)
            self._pressPosition = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            super().mouseReleaseEvent(event)

    def _dragTitle(self, pos: QPoint, finished: bool):
        if not self._dragging:
            if (pos - self._pressPosition).manhattanLength() < QApplication.startDragDistance():
                return
            self._dragging = True
        self.sigTitleDragged.emit(self.view, pos, finished)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.view.mapWidget().setCurrentMapView(self.view)
            self.renameView()
        else:
            super().mouseDoubleClickEvent(event)

    def renameView(self):
        title, accepted = QInputDialog.getText(
            self, self.tr('Rename map view'), self.tr('Name'), text=self.view.title())
        if accepted and title.strip():
            self.view.setTitle(title.strip())

    def contextMenuEvent(self, event):
        self.view.mapWidget().setCurrentMapView(self.view)
        menu = QMenu(self)
        menu.addAction(self.tr('Rename…'), self.renameView)
        menu.addAction(self.tr('Highlight map view'), self.view.actionHighlightMapView.trigger)
        menu.addAction(self.view.actionToggleMapViewHidden)
        menu.addSeparator()
        menu.addAction(self.view.actionAddMapLayer)
        menu.addAction(self.view.actionToggleCrosshairVisibility)
        menu.addAction(self.view.actionSetCrosshairStyle)
        menu.exec(event.globalPos())
        menu.deleteLater()


class MapViewFrame(QFrame):
    """One map view's title, canvas grid and selection border."""

    def __init__(self, view: MapView, parent: QFrame):
        super().__init__(parent)
        self.setObjectName('mapViewFrame')
        self.view = view
        self.selectionTimer = QTimer(self)
        self.selectionTimer.setSingleShot(True)
        self.selectionTimer.setInterval(500)
        self.selectionTimer.timeout.connect(self.updateBorder)
        self.title = MapViewTitleLabel(view, self)
        self.grid = QGridLayout()
        self.grid.setSpacing(1)
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setSpacing(1)
        self.box.addWidget(self.title)
        self.box.addLayout(self.grid)
        self.setVisible(view.isVisible())
        view.sigHighlightChanged.connect(self.updateBorder)
        self.updateBorder()

    def setTitleLayout(self, visible: bool, position: MapViewTitlePosition):
        vertical = position == MapViewTitlePosition.Left
        self.box.setDirection(QBoxLayout.Direction.LeftToRight if vertical else QBoxLayout.Direction.TopToBottom)
        self.title.setVertical(vertical)
        self.title.setVisible(visible)

    def showSelection(self, selected: bool):
        if selected:
            self.selectionTimer.start()
        else:
            self.selectionTimer.stop()
        self.updateBorder()

    def updateBorder(self):
        if self.view.isHighlighted():
            width, color = 3, 'red'
        elif self.selectionTimer.isActive():
            width, color = 2, 'palette(highlight)'
        else:
            width, color = 0, 'transparent'
        # Reserve a constant 3 px so changing selection never resizes the maps.
        margin = 3 - width
        self.box.setContentsMargins(margin, margin, margin, margin)
        self.setStyleSheet(f'QFrame#mapViewFrame {{ border: {width}px solid {color}; border-radius: 1px; }}')


class MapWidget(QFrame):
    """
    This widget contains all maps
    """

    class ViewMode(enum.Enum):

        MapViewByRows = 1,
        MapViewByCols = 2

    sigSpatialExtentChanged = pyqtSignal(SpatialExtent)
    sigCrosshairPositionChanged = pyqtSignal([QgsCoordinateReferenceSystem, QgsPointXY],
                                             [QgsCoordinateReferenceSystem, QgsPointXY, MapCanvas])
    sigCrsChanged = pyqtSignal(QgsCoordinateReferenceSystem)
    sigMapSizeChanged = pyqtSignal(QSize)
    sigAutoMapSizeChanged = pyqtSignal(bool)
    sigMapViewTitlesVisibleChanged = pyqtSignal(bool)
    sigMapViewTitleSettingsChanged = pyqtSignal()

    sigMapBackgroundColorChanged = pyqtSignal(QColor)
    sigMapTextColorChanged = pyqtSignal(QColor)
    sigMapTextFormatChanged = pyqtSignal(QgsTextFormat)
    sigMapsPerMapViewChanged = pyqtSignal(int, int)
    sigMapViewsChanged = pyqtSignal()
    sigMapViewAdded = pyqtSignal(MapView)
    sigMapViewRemoved = pyqtSignal(MapView)
    sigCurrentLayerChanged = pyqtSignal(QgsMapLayer)
    sigMapViewActivated = pyqtSignal(MapView)
    sigMapViewMoved = pyqtSignal(MapView, int)
    sigDateRangeChanged = pyqtSignal(object, object)
    sigCurrentDateChanged = pyqtSignal(TimeSeriesDate)
    sigCurrentLocationChanged = pyqtSignal([QgsCoordinateReferenceSystem, QgsPointXY],
                                           [QgsCoordinateReferenceSystem, QgsPointXY, QgsMapCanvas])
    sigVisibleDatesChanged = pyqtSignal(list)
    sigViewModeChanged = pyqtSignal(ViewMode)
    sigFilesDropped = pyqtSignal(list)

    def __init__(self, *args, **kwds):
        super(MapWidget, self).__init__(*args, **kwds)
        loadUi(DIR_UI / 'mapwidget.ui', self)

        self.setContentsMargins(1, 1, 1, 1)
        self.mGridFrame: QFrame
        self.mGrid: QGridLayout
        if not isinstance(self.mGrid, QGridLayout):
            raise TypeError('Expected self.mGrid to be QGridLayout')

        # Enable drag and drop
        self.setAcceptDrops(True)
        self.mGridFrame.setAcceptDrops(True)
        self.mDropIndicator = QFrame(self.mGridFrame)
        self.mDropIndicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.mDropIndicator.setStyleSheet('background-color: palette(highlight);')
        self.mDropIndicator.hide()

        self.mSyncLock = False
        self.mSyncQGISMapCanvasCenter: bool = False
        self.mLastQGISMapCanvasCenter: SpatialPoint = None
        self.mLastEOTSVMapCanvasCenter: SpatialPoint = None
        self.mMaxNumberOfCachedLayers = 0
        self.mProject = EOTimeSeriesViewerProject()
        self.mMapLayerCache = dict()
        self.mCanvasCache = dict()

        self.tbSliderDate: QLabel

        self.mCurrentMapCanvas: Optional[MapCanvas] = None

        self.mMapViews: List[MapView] = []
        self.mViewFrames: Dict[MapView, MapViewFrame] = {}
        self.mCanvases: Dict[MapView, List[MapCanvas]] = dict()
        self.mCanvasSignals = dict()
        self.mTimeSeries: Optional[TimeSeries] = None

        self.mMapToolKey: MapTools = MapTools.Pan

        self.mViewMode = MapWidget.ViewMode.MapViewByRows
        self.mMapViewColumns: int = 3
        self.mMapViewRows: int = 1

        self.mSpatialExtent: SpatialExtent = SpatialExtent.world()
        self.mCrsInitialized: bool = False

        self.mCurrentDate: Optional[TimeSeriesDate] = None
        self.mCurrentDateMode: str = 'center'

        self.mCrosshairPosition: Optional[SpatialPoint] = None

        self.mMapSize = QSize(200, 200)
        self.mAutoMapSize = True
        self.mTitleVisibility = MapViewTitleVisibility.Always
        self.mMapViewTitlesVisible = True
        self.mTitlePosition = MapViewTitlePosition.Left

        self.mMapTextFormat = EOTSVSettingsManager.settings().mapTextFormat
        self.mMapRefreshTimer = QTimer(self)
        self.mMapRefreshTimer.timeout.connect(self.timedRefresh)
        self.mMapRefreshTimer.setInterval(500)
        self.mMapRefreshTimer.start()
        self.mMapRefreshBlock: bool = False

        # define shortcuts
        self.actionForward.setShortcuts([QKeySequence(QKeySequence.StandardKey.MoveToNextChar)])
        self.actionBackward.setShortcuts([QKeySequence(QKeySequence.StandardKey.MoveToPreviousChar)])

        self.actionForwardFast.setShortcuts([QKeySequence(QKeySequence.StandardKey.MoveToNextWord),
                                             QKeySequence(Qt.Key.Key_D)])
        self.actionBackwardFast.setShortcuts([QKeySequence(QKeySequence.StandardKey.MoveToPreviousWord),
                                              QKeySequence(Qt.Key.Key_A)])

        self.actionLastDate.setShortcuts([QKeySequence(QKeySequence.StandardKey.MoveToEndOfLine),
                                          QKeySequence('Alt+D')])

        self.actionFirstDate.setShortcuts([QKeySequence(QKeySequence.StandardKey.MoveToStartOfLine),
                                           QKeySequence('Alt+A')])

        self.btnFirst.setDefaultAction(self.actionFirstDate)
        self.btnLast.setDefaultAction(self.actionLastDate)
        self.btnBackward.setDefaultAction(self.actionBackward)
        self.btnForward.setDefaultAction(self.actionForward)
        self.btnBackwardFast.setDefaultAction(self.actionBackwardFast)
        self.btnForwardFast.setDefaultAction(self.actionForwardFast)

        self.actionFirstDate.triggered.connect(self.moveToFirstTSD)
        self.actionLastDate.triggered.connect(self.moveToLastTSD)
        self.actionBackward.triggered.connect(self.moveToPreviousTSD)
        self.actionForward.triggered.connect(self.moveToNextTSD)
        self.actionBackwardFast.triggered.connect(self.moveToPreviousTSDFast)
        self.actionForwardFast.triggered.connect(self.moveToNextTSDFast)

        self.mTimeSlider.setTickInterval(0)
        self.mTimeSlider.setTracking(False)
        self.mTimeSlider.valueChanged.connect(self.onSliderValueChanged)
        self.mTimeSlider.sliderMoved.connect(self.onSliderMoved)

        self.mBlockExtentChange: bool = False

    def gridFrame(self) -> QFrame:
        """
        Returns the frame that contains all MapCanvases
        """
        return self.mGridFrame

    def removeUnrequiredProjectLayers(self):
        """
        Removes map layers from the project that are not needed for any map canvas
        """
        legend_layer_ids = set([layer.id() for layer in self.layers()])

        to_remove = []
        for lyr in self.project().mapLayers().values():
            if lyr.id() in legend_layer_ids:
                continue

            # sensor layer from map canvas, not listed in the legend tree
            # where it is represented by a proxy layer
            if SensorInstrument.PROPERTY_KEY in lyr.customPropertyKeys():
                continue

            # it seems this layer can be removed from the project
            to_remove.append(lyr.id())

        if len(to_remove) > 0:
            self.project().removeMapLayers(to_remove)
            # s = ""

    def close(self):

        # for c in self.mapCanvases():
        #    c.setLayers([])
        #    c.blockSignals(True)

        while len(self.mapViews()) > 0:

            mapView: MapView = self.mapViews()[0]
            logger.debug(f'Remove map view {mapView}')
            sensors = list(mapView.sensors())
            for s in sensors:
                mapView.removeSensor(s)
            for c in mapView.mapCanvases():
                c.setLayers([])
            self.removeMapView(mapView)

        self._freeUnusedMapLayers()
        self.mMapRefreshTimer.stop()

        QgsApplication.processEvents()
        import gc
        gc.collect()
        # SensorMockupDataProvider.ALL_INSTANCES
        SensorMockupDataProvider._release_sip_deleted()

        self.mMapLayerCache.clear()
        self.mProject.removeAllMapLayers()

        super().close()

    def clearCanvasGrid(self):
        """
        Cleans the MapCanvas Grid
        :return:
        :rtype:
        """
        if not isinstance(self.mGrid, QGridLayout):
            raise TypeError('Expected self.mGrid to be QGridLayout')
        while self.mGrid.count() > 0:
            frame = self.mGrid.takeAt(0).widget()
            for canvas in frame.findChildren(MapCanvas):
                self._disconnectCanvasSignals(canvas)
                canvas.setParent(None)
            frame.setParent(None)
            frame.deleteLater()
        self.mDropIndicator.hide()
        self.mCurrentMapCanvas = None
        self.mViewFrames.clear()
        self.mCanvases.clear()

    def messageBar(self) -> QgsMessageBar:
        """
        Returns the QgsMessageBar
        :return: QgsMessageBar
        """
        return self.mMessageBar

    def refresh(self):
        canvases = self.mapCanvases()
        for c in canvases:
            c.refresh()

    def setMapTextFormat(self, textFormat: QgsTextFormat) -> QgsTextFormat:

        if not equalTextFormats(textFormat, self.mMapTextFormat):
            self.mMapTextFormat = textFormat
            for mapView in self.mapViews():
                if not isinstance(mapView, MapView):
                    raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
                mapView.setMapTextFormat(textFormat)
            self.sigMapTextFormatChanged.emit(self.mapTextFormat())
        return self.mapTextFormat()

    def mapTextFormat(self) -> QgsTextFormat:
        return self.mMapTextFormat

    def setMapTool(self, mapToolKey: MapTools):

        if self.mMapToolKey != mapToolKey:
            self.mMapToolKey = mapToolKey

            for c in self.mapCanvases():
                if not isinstance(c, MapCanvas):
                    raise TypeError(f'Expected c to be MapCanvas, got {type(c).__name__}')
                mts = c.mapTools()
                mts.activate(self.mMapToolKey)

    def visibleTSDs(self) -> List[TimeSeriesDate]:
        """
        Returns the list of currently shown TimeSeriesDates.
        :return: [list-of-TimeSeriesDates]
        """
        for mv in self.mMapViews:
            tsds = []
            for c in self.mCanvases[mv]:
                if isinstance(c.tsd(), TimeSeriesDate):
                    tsds.append(c.tsd())

            return sorted(tsds)
        return []

    def spatialExtent(self) -> SpatialExtent:
        """
        Returns the current SpatialExtent
        :return: SpatialExtent
        """
        for c in self.mapCanvases():
            ext = SpatialExtent.fromMapCanvas(c)
            self.mSpatialExtent = ext
            return ext
        # backup: latest spatial extent stored
        return self.mSpatialExtent

    def setSpatialExtent(self, *args) -> SpatialExtent:
        """
        Sets a SpatialExtent to all MapCanvases.
        Arguments can be those to construct a SpatialExtent
        :param extent: SpatialExtent
        :return: SpatialExtent the current SpatialExtent
        """

        if len(args) == 1 and type(args[0]) is QgsRectangle:
            extent = SpatialExtent(self.crs(), args[0])
        else:
            if isinstance(args[0], SpatialExtent):
                extent = args[0]
            else:
                extent = SpatialExtent(*args)

        try:
            if not isinstance(extent, SpatialExtent):
                raise AssertionError('Expected SpatialExtent, but got {} {}'.format(type(extent), extent))
        except Exception as ex:
            traceback.print_exception(*sys.exc_info())
            raise ex

        if self.mBlockExtentChange:
            return self.mSpatialExtent

        ext = extent.toCrs(self.crs())
        # if not isinstance(ext, SpatialExtent):
        #     s = ""
        #     last resort: zoom to CRS boundaries

        if isinstance(ext, SpatialExtent) and ext != self.mSpatialExtent:

            # with BlockExtentChange(self) as blocker:
            with BlockExtentChange(self):
                self.mSpatialExtent = ext
                logger.debug(f'new extent: {self.mSpatialExtent}')
                for c in self.mapCanvases():
                    if not isinstance(c, MapCanvas):
                        raise TypeError(f'Expected c to be MapCanvas, got {type(c).__name__}')
                    c.setSpatialExtent(ext)
                    c.refresh()
                    # c.addToRefreshPipeLine(self.mSpatialExtent)
            self.sigSpatialExtentChanged.emit(ext.__copy__())

        return ext

    def setSpatialCenter(self, *args):
        """
        Sets the spatial center of all MapCanvases
        :param centerNew: SpatialPoint
        """
        centerNew = SpatialPoint(*args)
        if not isinstance(centerNew, SpatialPoint):
            raise TypeError(f'Expected centerNew to be SpatialPoint, got {type(centerNew).__name__}')
        extent = self.spatialExtent()

        if isinstance(extent, SpatialExtent):
            centerOld = extent.center()
            centerNew = centerNew.toCrs(extent.crs())
            if centerNew != centerOld and isinstance(centerNew, SpatialPoint):
                extent = extent.__copy__()
                extent.setCenter(centerNew)
                self.setSpatialExtent(extent)

    def spatialCenter(self) -> SpatialPoint:
        """
        Return the center of all map canvas
        :return: SpatialPoint
        """
        return self.spatialExtent().spatialCenter()

    def setCrs(self, crs: QgsCoordinateReferenceSystem) -> QgsCoordinateReferenceSystem:
        """
        Sets the MapCanvas CRS.
        :param crs: QgsCoordinateReferenceSystem
        :return: QgsCoordinateReferenceSystem
        """
        crs = QgsCoordinateReferenceSystem(crs)

        if self.crs() == crs:
            return crs

        if self.mBlockExtentChange:
            return self.crs()

        # with BlockExtentChange(self) as blocker:
        with BlockExtentChange(self):
            canvases = self.mapCanvases()
            if len(canvases) > 0:
                for i, c in enumerate(self.mapCanvases()):
                    c.setDestinationCrs(crs)
                    if i == 0:
                        self.mSpatialExtent = SpatialExtent.fromMapCanvas(c)
            else:
                new_extent = self.mSpatialExtent.toCrs(crs)
                if isinstance(new_extent, SpatialExtent):
                    self.mSpatialExtent = new_extent
                else:
                    self.mSpatialExtent = SpatialExtent(QgsCoordinateReferenceSystem('EPSG:4326'),
                                                        crs.bounds()).toCrs(crs)
        self.sigCrsChanged.emit(crs)

        return self.crs()

    def timedRefresh(self, load_async: Optional[bool] = None) -> bool:
        """
        Calls the timedRefresh() routine for all MapCanvases
        """
        if self.mMapRefreshBlock:
            return False
            pass

        if load_async is None:
            load_async = EOTSVSettingsManager.settings().qgsTaskAsync is True

        self.mMapRefreshBlock = True
        try:
            # with Lock() as lock:
            with Lock():

                # print('# TIMED REFRESH')

                # with MapWidgetTimedRefreshBlocker(self):

                retry_after = 60  # seconds to wait to try to reload a missing source
                t = datetime.datetime.now()

                for (uri, last_try) in list(MapCanvas.MISSING_SOURCES.items()):
                    dt = t - last_try
                    if dt.total_seconds() > retry_after:
                        MapCanvas.MISSING_SOURCES.pop(uri)

                if self.mSyncQGISMapCanvasCenter:
                    self.syncQGISCanvasCenter()

                canvases = self.mapCanvases()

                for c in canvases:
                    c.timedRefresh(load_async=load_async)

        except Exception as ex:
            logger.exception(str(ex))
        self.mMapRefreshBlock = False
        return True

    def layers(self) -> List[QgsMapLayer]:
        """Returns all QgsMapLayers that are shown in all map view layer trees"""
        layers = []
        for mv in self.mapViews():
            for lyr in mv.layers():
                if lyr not in layers:
                    layers.append(lyr)
        return layers

    def currentLayer(self) -> Optional[QgsMapLayer]:
        mv = self.currentMapView()
        if isinstance(mv, MapView):
            return mv.currentLayer()
        return None

    def currentMapCanvas(self) -> Optional[MapCanvas]:
        return self.mCurrentMapCanvas

    def setCurrentMapCanvas(self, mapCanvas: MapCanvas):
        if not isinstance(mapCanvas, MapCanvas):
            raise TypeError(f'Expected mapCanvas to be MapCanvas, got {type(mapCanvas).__name__}')
        view = mapCanvas.mapView()
        if mapCanvas not in self.mCanvases.get(view, []):
            raise ValueError('Unknown map canvas')
        previous = self.currentMapView()
        self.mCurrentMapCanvas = mapCanvas
        mapCanvas.setProperty(KEY_LAST_CLICKED, time.time())
        if previous != view:
            if previous is not None:
                self.mViewFrames[previous].showSelection(False)
            self.mViewFrames[view].showSelection(True)
        self.sigMapViewActivated.emit(view)

    def currentMapView(self) -> Optional[MapView]:
        return self.mCurrentMapCanvas.mapView() if self.mCurrentMapCanvas is not None else None

    def setCurrentMapView(self, mapView: MapView):
        if not isinstance(mapView, MapView):
            raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
        if mapView not in self.mMapViews:
            raise ValueError('Unknown map view')
        previous = self.currentMapView()
        if previous == mapView:
            self.mViewFrames[mapView].showSelection(True)
        position = self.mCanvases[previous].index(self.mCurrentMapCanvas) if previous is not None else 0
        self.setCurrentMapCanvas(self.mCanvases[mapView][position])

    def _onTitleDragged(self, view: MapView, globalPosition: QPoint, finished: bool):
        pos = self.mGridFrame.mapFromGlobal(globalPosition)
        self.mDropIndicator.hide()
        for index, target in enumerate(self.mMapViews):
            frame = self.mViewFrames[target]
            if target == view or not frame.isVisible() or not frame.geometry().contains(pos):
                continue
            if finished:
                self.moveMapView(view, index)
            else:
                edge = frame.y() if index < self.mMapViews.index(view) else frame.geometry().bottom() - 2
                self.mDropIndicator.setGeometry(frame.x(), edge, frame.width(), 3)
                self.mDropIndicator.raise_()
                self.mDropIndicator.show()
            break

    def moveMapView(self, view: MapView, index: int):
        """Move a view to a zero-based row without recreating its canvases."""
        if not 0 <= index < len(self.mMapViews):
            raise IndexError(f'Invalid map view row: {index}')
        old = self.mMapViews.index(view)
        if old == index:
            return
        self.mMapViews.insert(index, self.mMapViews.pop(old))
        for frame in self.mViewFrames.values():
            self.mGrid.removeWidget(frame)
        for row, item in enumerate(self.mMapViews):
            self.mGrid.addWidget(self.mViewFrames[item], row, 0)
        self.sigMapViewMoved.emit(view, index)
        self.sigMapViewsChanged.emit()

    MKeyMapSize = 'map_size'
    MKeyAutoMapSize = 'auto_map_size'
    MKeyMapViewTitlesVisible = 'map_view_titles_visible'
    MKeyTitleVisibility = 'map_view_title_visibility'
    MKeyTitlePosition = 'map_view_title_position'
    MKeyCrs = 'crs'
    MKeyMapsPerView = 'maps_per_view'
    MKeyMapViews = 'map_views'
    MKeyCurrentDate = 'current_date'
    MKeyCurrentExtent = 'extent'
    MKeyAuxMapLayers = '_aux_map_layers'

    def asMap(self) -> dict:
        """
        Returns the current visualisation settings as dict, to be serialized in a JSON dump.
        :return: dict
        """
        current_date = self.currentDate()
        d = {self.MKeyMapSize: [self.mapSize().width(), self.mapSize().height()],
             self.MKeyCrs: self.crs().toWkt(),
             self.MKeyAutoMapSize: self.autoMapSize(),
             self.MKeyMapViewTitlesVisible: self.mapViewTitlesVisible(),
             self.MKeyTitleVisibility: self.mTitleVisibility.value,
             self.MKeyTitlePosition: self.mTitlePosition.value,
             self.MKeyMapsPerView: self.mapsPerMapView(),
             self.MKeyMapViews: [mv.asMap() for mv in self.mapViews()],
             self.MKeyCurrentDate: current_date.dtg().toString(Qt.DateFormat.ISODateWithMs)
             if current_date is not None else None,
             self.MKeyCurrentExtent: self.spatialExtent().asWktPolygon(),
             }

        # basic storing of aux map layers. relates to https://github.com/jakimowb/eo-time-series-viewer/issues/12
        # to be replaced by proper layer-tree reconstruction
        aux_map_layers = {}
        aux_mapview_layers = []
        for mv in self.mapViews():
            mv_layer_info = []
            for lyr in mv.layers():
                if not has_sensor_id(lyr):
                    if lyr.id() not in aux_map_layers:
                        info_source = {
                            'id': lyr.id(),
                            'source': lyr.source(),
                            'provider': lyr.dataProvider().name(),
                            'class': lyr.__class__.__name__,
                            'name': lyr.name(),
                            'style': layerStyleString(lyr, QgsMapLayer.StyleCategory.AllStyleCategories)}
                        aux_map_layers[lyr.id()] = info_source
                    mv_layer_info.append(lyr.id())
            aux_mapview_layers.append(mv_layer_info)

        d[self.MKeyAuxMapLayers] = {
            'sources': aux_map_layers,
            'map_views': aux_mapview_layers
        }
        return d

    def allProxyLayers(self) -> List[QgsRasterLayer]:
        """
        Returns all QgsRasterLayers that are used as SensorProxyLayer inside the layer trees.
        :return:
        """
        layers = []
        for mv in self.mapViews():
            layers.extend(mv.sensorProxyLayers())
        return layers

    def _allReds(self, skip_refresh: bool = False):
        """
        For debugging only. Returns all minimum values of red-band contrast enhancements.
        :return:
        """
        if not skip_refresh:
            QgsApplication.processEvents()
            self.timedRefresh()
            QgsApplication.processEvents()
            self.timedRefresh()
            QgsApplication.processEvents()

        reds = []
        for lyr in self.allProxyLayers():
            if isinstance(lyr.renderer(), QgsMultiBandColorRenderer):
                reds.append(lyr.renderer().redContrastEnhancement().minimumValue())
        reds = ['nan' if math.isnan(r) else r for r in reds]
        return reds

    def fromMap(self, data: dict, feedback: QgsProcessingFeedback = QgsProcessingFeedback()):

        self.removeAllMapViews()

        if self.MKeyTitleVisibility in data:
            self.setMapViewTitleVisibility(MapViewTitleVisibility(data[self.MKeyTitleVisibility]))
        else:
            self.setMapViewTitlesVisible(data.get(self.MKeyMapViewTitlesVisible, True))
        self.setMapViewTitlePosition(MapViewTitlePosition(data.get(self.MKeyTitlePosition, 'left')))

        # Projects saved before automatic sizing used a fixed map size.
        if self.MKeyMapSize in data:
            self.setMapSize(QSize(*data[self.MKeyMapSize]), auto=data.get(self.MKeyAutoMapSize, False))
        else:
            self.setAutoMapSize(data.get(self.MKeyAutoMapSize, True))

        if wkt := data.get(self.MKeyCrs):
            crs = QgsCoordinateReferenceSystem.fromWkt(wkt)
            if crs.isValid():
                self.setCrs(crs)

        if maps_per_view := data.get(self.MKeyMapsPerView):
            cols, rows = maps_per_view
            self.setMapsPerMapView(cols, rows)

        for mv in data.get(self.MKeyMapViews, []):
            mapView = MapView()
            mapView.setTimeSeries(self.timeSeries())
            mapView.fromMap(mv)

            self.addMapView(mapView)

        if current_date := data.get(self.MKeyCurrentDate):
            tsd = self.timeSeries().findDate(current_date)

            if isinstance(tsd, TimeSeriesDate):
                self.setCurrentDate(tsd)

        if extent := data.get(self.MKeyCurrentExtent):
            extent = QgsRectangle.fromWkt(extent)
            self.setSpatialExtent(SpatialExtent(self.crs(), extent))

        # CLASS2INIT = {c.__name__: c for c in [QgsVectorLayer, QgsRasterLayer]}

        if aux_layers := data.get(self.MKeyAuxMapLayers):
            new_layers = dict()
            if sources := aux_layers.get('sources'):

                for oldId, sourceInfo in sources.items():
                    clsName = sourceInfo.get('class')
                    source = sourceInfo.get('source')
                    name = sourceInfo.get('name')
                    provider = sourceInfo.get('provider')

                    if not (source and name and provider):
                        continue

                    lyr = None
                    # check for layers that already exist, e.g. because we
                    # call load project within the same session
                    # check QGIS and internal layers
                    for store in [self.mProject, QgsProject.instance()]:
                        if existingLayer := store.mapLayer(oldId):
                            if existingLayer.isValid():
                                lyr = existingLayer
                                break

                    if lyr is None:
                        if clsName == QgsVectorLayer.__name__:
                            lyr = QgsVectorLayer(source, name, providerLib=provider)
                        elif clsName == QgsRasterLayer.__name__:
                            lyr = QgsRasterLayer(source, name, providerType=provider)
                    if isinstance(lyr, QgsMapLayer) and lyr.isValid():
                        if styleXml := sourceInfo.get('style'):
                            setLayerStyleString(lyr, styleXml)

                            new_layers[oldId] = lyr

            self.mProject.addMapLayers(new_layers.values())

            for i_mv, mv_layer_ids in enumerate(aux_layers.get('map_views', [])):
                if i_mv >= len(self.mapViews()):
                    break
                new_mv: MapView = self.mapViews()[i_mv]
                new_mv_layers = []
                for oldId in mv_layer_ids:
                    lyrNew = new_layers.get(oldId)
                    if isinstance(lyrNew, QgsMapLayer):
                        new_mv_layers.append(lyrNew)
                existing_layers = new_mv.layers()
                for lyr in reversed(new_mv_layers):
                    if lyr not in existing_layers:
                        new_mv.addLayer(lyr)

    def usedLayers(self) -> List[QgsMapLayer]:
        layers = set()
        for c in self.mapCanvases():
            layers = layers.union(set(c.layers()))
        return list(layers)

    def crs(self) -> QgsCoordinateReferenceSystem:
        # returns the used CRS
        for c in self.mapCanvases():
            return c.mapSettings().destinationCrs()

        # backup:
        return self.spatialExtent().crs()

    def setTimeSeries(self, ts: TimeSeries) -> TimeSeries:
        if ts is not None and not isinstance(ts, TimeSeries):
            raise TypeError('Expected a TimeSeries or None')

        if isinstance(self.mTimeSeries, TimeSeries):
            self.mTimeSeries.sigVisibilityChanged.disconnect(self._updateCanvasDates)
            self.mTimeSeries.sigTimeSeriesDatesRemoved.disconnect(self._updateCanvasDates)
            self.mTimeSeries.sigTimeSeriesDatesAdded.disconnect(self._updateSliderRange)
            self.mTimeSeries.sigTimeSeriesDatesRemoved.disconnect(self._updateSliderRange)
            self.mTimeSeries.sigFindOverlapTaskFinished.disconnect(self._updateCanvasDates)
            self.mTimeSeries.sigSensorNameChanged.disconnect(self._updateCanvasAppearance)
            self.mTimeSeries.sigSensorAdded.disconnect(self.addSensor)
            self.mTimeSeries.sigSensorRemoved.disconnect(self.removeSensor)

        self.mTimeSeries = ts
        if isinstance(self.mTimeSeries, TimeSeries):
            self.mTimeSeries.sigVisibilityChanged.connect(self._updateCanvasDates)
            self.mTimeSeries.sigTimeSeriesDatesRemoved.connect(self._updateCanvasDates)
            self.mTimeSeries.sigFindOverlapTaskFinished.connect(self._updateCanvasDates)
            self.mTimeSeries.sigTimeSeriesDatesAdded.connect(self._updateSliderRange)
            self.mTimeSeries.sigTimeSeriesDatesRemoved.connect(self._updateSliderRange)
            self.mTimeSeries.sigSensorNameChanged.connect(self._updateCanvasAppearance)
            self.mTimeSeries.sigSensorAdded.connect(self.addSensor)
            self.mTimeSeries.sigSensorRemoved.connect(self.removeSensor)
            if len(self.mTimeSeries) > 0:
                # self.mCurrentDate = self.mTimeSeries[0]
                self.setCurrentDate(self.mTimeSeries[0], 'start')
            else:
                self.mTimeSeries.sigTimeSeriesDatesAdded.connect(self.onSetInitialCurrentDate)
            self._updateSliderRange()

        return self.timeSeries()

    def addSensor(self, sensor: SensorInstrument):
        """
        Adds a new SensorInstrument
        :param sensor: SensorInstrument
        """
        for mapView in self.mapViews():
            mapView.addSensor(sensor)

    def removeSensor(self, sensor: SensorInstrument):
        """
        Removes a Sensor
        :param sensor: SensorInstrument
        """
        for mapView in self.mapViews():
            if not isinstance(mapView, MapView):
                raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
            mapView.removeSensor(sensor)

    def onSetInitialCurrentDate(self):
        if len(self.timeSeries()) > 0:
            self.setCurrentDate(self.timeSeries().tsds(sort=True)[0])
            self.mTimeSeries.sigTimeSeriesDatesAdded.disconnect(self.onSetInitialCurrentDate)

    def _updateSliderRange(self):

        slider = self.timeSlider()
        if not isinstance(slider, QSlider):
            raise TypeError(f'Expected slider to be QSlider, got {type(slider).__name__}')
        n = len(self.timeSeries())
        slider.setRange(0, n - 1)
        slider.setEnabled(n > 0)

        if n > 10:
            pageStep = int(n / 100) * 10
            slider.setTickInterval(pageStep)
        else:
            pageStep = 5
            slider.setTickInterval(0)

        slider.setPageStep(pageStep)

        if False and n > 0:
            tsd = self.currentDate()
            if isinstance(tsd, TimeSeriesDate) and tsd in self.timeSeries():
                i = self.timeSeries()[:].index(tsd)
                slider.setValue(i + 1)
        self._updateSliderDate()
        self._updateSliderCss()

    # def resizeEvent(self, *args, **kwds):
    #    super().resizeEvent(*args, **kwds)
    #    self._updateSliderCss()

    def _updateSliderCss(self):
        visible_dates = self.visibleTSDs()
        dateS = self.sliderDate()
        # css = self.mTimeSlider.styleSheet()

        px_width = self.mTimeSlider.width()
        # n = len(self.timeSeries())
        if self.mTimeSlider.maximum() <= 0 or len(visible_dates) == 0 or not isinstance(dateS, TimeSeriesDate):
            px_start_left = 0
            px_start_right = 0
        else:
            sorted_tsds = self.timeSeries().tsds(sort=True)
            # iS = sorted_tsds.index(dateS)
            i0 = sorted_tsds.index(visible_dates[0])
            i1 = sorted_tsds.index(visible_dates[-1])
            # iS = self.timeSeries().mTSDs.index(dateS)
            # i0 = self.timeSeries().mTSDs.index(visible_dates[0])
            # i1 = self.timeSeries().mTSDs.index(visible_dates[-1])

            px_per_date = px_width / self.mTimeSlider.maximum()
            # px_dateS = int(self.mTimeSlider.value() * px_per_date)
            px_start_left = int(i0 * px_per_date)
            px_start_right = px_width - int(i1 * px_per_date)
        # handle_width = 12 if n < 1 else max(12, int(px_width * (len(visible_dates) / n)))
        css = """
QSlider::groove:horizontal {{
    border: 1px solid #999999;
    height: 8px; /* Keep the groove height fixed. */
    /* background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #B1B1B1, stop:1 #c4c4c4);*/
    /*
    position: absolute;
    left: 10px;
    right: 10px;
    */
    /*width: 25px 100;*/
    margin: 2px 0;
}}

QSlider::handle:horizontal {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #b4b4b4, stop:1 #8f8f8f);
    border: 1px solid #5c5c5c;
    width: 24px;
    margin: -2px 0; /* handle is placed by default on the contents rect of the groove. Expand outside the groove */
    border-radius: 3px;
}}

QSlider::sub-page {{
    border: 1px solid lightgrey;
    border-right: none;
    background: yellow;
    margin: 0 0 0 {};
}}

QSlider::add-page {{
    border: 1px solid lightgrey;
    border-left: none;
    background: yellow;
    margin: 0 {} 0 0;
}}
        """.format(px_start_left, px_start_right)
        self.mTimeSlider.setStyleSheet(css)

    def onSliderMoved(self, value: int):
        self._updateSliderDate(value)

    def _updateSliderDate(self, i=None):
        tsd = self.sliderDate(i)
        if isinstance(tsd, TimeSeriesDate):
            dtgString = ImageDateUtils.shortISODateString(tsd.dtg())
            self.tbSliderDate.setText('{}({:03})'.format(dtgString, tsd.doy()))
            # self.tbSliderDate.setToolTip(''{}({:03})'.format(tsd.date(), tsd.doy())')
        else:
            self.tbSliderDate.setText('')

    def onSliderValueChanged(self):
        tsd = self.sliderDate()
        if isinstance(tsd, TimeSeriesDate):
            self.setCurrentDate(tsd)

    def sliderDate(self, i: int = None) -> Optional[TimeSeriesDate]:
        """
        Returns the TimeSeriesDate related to slider value i
        :param i: slider value
        :return: TimeSeriesDate
        """
        if i is None:
            i = self.mTimeSlider.value()
        if isinstance(self.mTimeSeries, TimeSeries):
            visible_dates = self.mTimeSeries.visibleTSDs()
            if len(visible_dates) == 0:
                return None
            i = min(i, len(visible_dates) - 1)
            i = max(i, 0)
            return visible_dates[i]
        return None

    def timeSeries(self) -> TimeSeries:
        return self.mTimeSeries

    def setMode(self, mode: ViewMode):

        if mode != self.mViewMode:
            self.mViewMode = mode
            self._updateGrid()
            self.sigViewModeChanged.emit(self.mViewMode)

    def setRowsPerMapView(self, n: int):
        if n < 1:
            raise ValueError('Expected at least one item')
        self.mMapViewRows = n

    def rowsPerMapView(self) -> int:
        return self.mMapViewRows

    def setMapsPerMapView(self, cols: int, rows: int) -> int:
        """
        Sets the number of maps per map viewe
        :param n: int
        :return: int, number of maps per map view
        """
        if cols <= 0:
            raise ValueError('Column count must be positive')
        if rows <= 0:
            raise ValueError('Row count must be positive')

        if self.mapsPerMapView() != (cols, rows):
            self.mMapViewColumns = cols
            self.mMapViewRows = rows
            self._updateGrid()
            self.timeSlider().setPageStep(max(1, cols * rows))
            self.sigMapsPerMapViewChanged.emit(self.mMapViewColumns, self.mMapViewRows)
            self._updateSliderRange()
        return self.mapsPerMapView()

    def mapsPerMapView(self) -> Tuple[int, int]:
        """
        Returns the number of maps per map view as tuple of columns x rows
        :return: (int, int)
        """
        return self.mMapViewColumns, self.mMapViewRows

    def mapViewTitlesVisible(self) -> bool:
        return self.mMapViewTitlesVisible

    def setMapViewTitlesVisible(self, visible: bool):
        self.setMapViewTitleVisibility(MapViewTitleVisibility.Always if visible else MapViewTitleVisibility.Never)

    def mapViewTitleVisibility(self) -> MapViewTitleVisibility:
        return self.mTitleVisibility

    def setMapViewTitleVisibility(self, visibility: MapViewTitleVisibility):
        if visibility != self.mTitleVisibility:
            self.mTitleVisibility = visibility
            self._updateMapViewTitles()
            self.sigMapViewTitleSettingsChanged.emit()

    def mapViewTitlePosition(self) -> MapViewTitlePosition:
        return self.mTitlePosition

    def setMapViewTitlePosition(self, position: MapViewTitlePosition):
        if position != self.mTitlePosition:
            self.mTitlePosition = position
            self._updateMapViewTitles()
            self.sigMapViewTitleSettingsChanged.emit()

    def _updateMapViewTitles(self):
        visible = self.mTitleVisibility == MapViewTitleVisibility.Always or (
            self.mTitleVisibility == MapViewTitleVisibility.Multiple and len(self.mMapViews) > 1)
        for frame in self.mViewFrames.values():
            frame.setTitleLayout(visible, self.mTitlePosition)
        if self.mMapViewTitlesVisible != visible:
            self.mMapViewTitlesVisible = visible
            self.sigMapViewTitlesVisibleChanged.emit(visible)

    def autoMapSize(self) -> bool:
        return self.mAutoMapSize

    def setAutoMapSize(self, enabled: bool):
        self.setMapSize(self.mMapSize, auto=enabled)

    def setMapSize(self, size: QSize, *, auto: bool = False) -> QSize:
        """Set the fixed canvas dimensions. Explicit sizes select fixed mode by default."""
        if not isinstance(size, QSize):
            raise TypeError(f'Expected size to be QSize, got {type(size).__name__}')
        size_changed = size != self.mMapSize
        mode_changed = auto != self.mAutoMapSize
        self.mMapSize = QSize(size)
        self.mAutoMapSize = auto
        if mode_changed:
            alignment = Qt.AlignmentFlag(0) if auto else Qt.AlignmentFlag.AlignCenter
            self.verticalLayout.setAlignment(self.mGridFrame, alignment)
        if mode_changed or (size_changed and not auto):
            for canvas in self.mapCanvases():
                if auto:
                    canvas.setMinimumSize(0, 0)
                    canvas.setMaximumSize(QWIDGETSIZE_MAX, QWIDGETSIZE_MAX)
                else:
                    canvas.setFixedSize(size)
        if size_changed:
            self.sigMapSizeChanged.emit(size)
        if mode_changed:
            self.sigAutoMapSizeChanged.emit(auto)
        return self.mapSize()

    def mapSize(self) -> QSize:
        """Return the dimensions reserved for fixed sizing, even while fitting the grid."""
        return QSize(self.mMapSize)

    def mapCanvases(self) -> List[MapCanvas]:
        """
        Returns all MapCanvases
        :return: [list-of-MapCanvases]
        """
        return [canvas for view in self.mMapViews for canvas in self.mCanvases.get(view, [])]

    def mapViewCanvases(self, mapView: MapView) -> List[MapCanvas]:
        """
        Returns the MapCanvases related to a MapView, sorted in temporal order
        :param mapView: MapView
        :return: [list-of-MapCanvases]
        """
        A = []
        B = []
        for c in self.mCanvases.get(mapView, []):
            if isinstance(c.tsd(), TimeSeriesDate):
                A.append(c)
            else:
                B.append(c)

        return sorted(A, key=lambda c: c.tsd()) + B

    def moveToNextTSD(self):

        cd = self.currentDate()

        tsds = self.timeSeries().visibleTSDs()
        if len(tsds) == 0:
            return
        if cd:
            for tsd in tsds:
                if not isinstance(tsd, TimeSeriesDate):
                    raise TypeError(f'Expected tsd to be TimeSeriesDate, got {type(tsd).__name__}')
                if tsd > cd:
                    self.setCurrentDate(tsd)
                    break

    def moveToPreviousTSD(self):
        tsds = reversed(self.timeSeries().visibleTSDs())
        cd = self.currentDate()
        if cd:
            for tsd in tsds:
                if tsd < cd:
                    self.setCurrentDate(tsd)
                    break

    def moveToNextTSDFast(self):
        visibleAll = self.timeSeries().visibleTSDs()
        visibleNow = self.visibleTSDs()
        n_maps = self.mMapViewColumns * self.mMapViewRows
        if len(visibleNow) > 0 and len(visibleAll) > 0:
            tsdLast = visibleNow[-1]
            i0 = closest_index(tsdLast, visibleAll)
            i = min(i0 + int(0.5 * n_maps), len(visibleAll) - 1)
            self.setCurrentDate(visibleAll[i])

    def moveToPreviousTSDFast(self):
        visibleAll = self.timeSeries().visibleTSDs()
        visibleNow = self.visibleTSDs()
        n_maps = self.mMapViewColumns * self.mMapViewRows
        if len(visibleNow) > 0 and len(visibleAll) > 0:
            tsdFirst = visibleNow[0]
            i0 = closest_index(tsdFirst, visibleAll)
            i = max(0, i0 - int(math.ceil(0.5 * n_maps)))
            self.setCurrentDate(visibleAll[i])

    def moveToFirstTSD(self):
        for tsd in self.timeSeries().tsds(sort=True):
            if tsd.checkState():
                self.setCurrentDate(tsd)
                return
        # s = ""

    def moveToLastTSD(self):
        for tsd in reversed(self.timeSeries().tsds(sort=True)):
            if tsd.checkState():
                self.setCurrentDate(tsd)
                return
        # s = ""

    def setCurrentDate(self, tsd: Union[TimeSeriesDate, QDateTime],
                       mode: str = 'center') -> TimeSeriesDate:
        """
        Sets the current TimeSeriesDate, i.e. the "center" date of all dates to be shown
        :param tsd: TimeSeriesDate or QDateTime
        :param mode: where the tsd should be set in the row of map canvas. can be 'center', 'start' or 'end' of
                     map canvases.
        :return: TimeSeriesDate
        """
        if mode not in ['center', 'start', 'end']:
            raise ValueError('Unknown date positioning mode')
        if not isinstance(tsd, TimeSeriesDate):
            tsd = self.timeSeries().findDate(tsd)

        if not isinstance(tsd, TimeSeriesDate):
            raise TypeError(f'Expected tsd to be TimeSeriesDate, got {type(tsd).__name__}')
        b = tsd != self.mCurrentDate or mode != self.mCurrentDateMode \
            or (len(self.mapCanvases()) > 0 and self.mapCanvases()[0].tsd() is None)

        self.mCurrentDate = tsd
        self.mCurrentDateMode = mode

        visible_dates = self.timeSeries().visibleTSDs()

        if b:
            self._updateCanvasDates()
            i = visible_dates.index(self.mCurrentDate)

            if self.mTimeSlider.value() != i:
                # with SignalBlocker(self.mTimeSlider) as blocker:
                with SignalBlocker(self.mTimeSlider):
                    self.mTimeSlider.setValue(i)

            self.sigCurrentDateChanged.emit(self.mCurrentDate)

        if isinstance(self.currentDate(), TimeSeriesDate):
            i = visible_dates.index(self.currentDate())
            canForward = i < len(self.mTimeSeries) - 1
            canBackward = i > 0
        else:
            canForward = canBackward = False

        for a in [self.actionForward, self.actionForwardFast, self.actionLastDate]:
            a.setEnabled(canForward)

        for a in [self.actionBackward, self.actionBackwardFast, self.actionFirstDate]:
            a.setEnabled(canBackward)
        self._updateSliderCss()

        # update slider CSS
        # set CSS
        return self.mCurrentDate

    def timeSlider(self) -> QSlider:
        return self.mTimeSlider

    def currentDate(self) -> Optional[TimeSeriesDate]:
        """
        Returns the current TimeSeriesDate
        :return: TimeSeriesDate
        """
        return self.mCurrentDate

    def currentDateRange(self) -> Tuple[Optional[QDateTime], Optional[QDateTime]]:
        """
        Returns the date range that is visualized by map canvases
        :return:
        """
        tsds = self.visibleTSDs()
        if len(tsds) > 0:
            return tsds[0].dtg(), tsds[-1].dtg()
        else:
            return None, None

    def createMapView(self, name: str = None) -> MapView:
        """
        Create a new MapView
        :return: MapView
        """
        mapView = MapView()

        n = len(self.mapViews()) + 1
        if isinstance(name, str) and len(name) > 0:
            title = name
        else:
            title = 'Map View {}'.format(n)
            while title in [m.title() for m in self.mapViews()]:
                n += 1
                title = 'Map View {}'.format(n)
        if n == 1:
            pass
            # mapView.optionShowDate.setChecked(True)
            # mapView.optionShowSensorName.setChecked(True)

        mapView.setTitle(title)
        self.addMapView(mapView)
        return mapView

    def addMapView(self, mapView: MapView) -> Optional[MapView]:
        """
        Adds a MapView
        :param mapView: MapView
        :return: MapView
        """
        if not isinstance(mapView, MapView):
            raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
        if mapView in self.mMapViews:
            return None
        mapView.setTimeSeries(self.timeSeries())
        self.mMapViews.append(mapView)

        mapView.setMapWidget(self)

        # connect signals
        # mapView.sigShowProfiles.connect(self.sigShowProfiles)
        mapView.sigCanvasAppearanceChanged.connect(self._updateCanvasAppearance)
        mapView.sigCrosshairChanged.connect(self._updateCrosshair)
        mapView.sigCurrentLayerChanged.connect(self.onCurrentMapViewLayerChanged)
        mapView.layersRemoved.connect(self.removeUnrequiredProjectLayers)
        self._updateGrid()
        self._updateCrosshair(mapView=mapView)
        self.sigMapViewsChanged.emit()
        self.sigMapViewAdded.emit(mapView)

        return mapView

    def onCurrentMapViewLayerChanged(self, layer: QgsMapLayer):
        mapView = self.sender()
        if isinstance(mapView, MapView) and mapView != self.currentMapView():
            self.setCurrentMapView(mapView)
        self.sigCurrentLayerChanged.emit(layer)

    def removeAllMapViews(self):

        to_remove = reversed(self.mMapViews)
        for mv in to_remove:
            self.removeMapView(mv)

    def removeMapView(self, mapView: MapView) -> Optional[MapView]:
        """
        Removes a MapView
        :param mapView: Mapview
        :return: MapView
        """
        if not isinstance(mapView, MapView):
            return None
        if mapView in self.mMapViews:
            self.mMapViews.remove(mapView)
            mapView.setMapWidget(None)
            mapView.sigCanvasAppearanceChanged.disconnect(self._updateCanvasAppearance)
            mapView.sigCrosshairChanged.disconnect(self._updateCrosshair)
            mapView.sigCurrentLayerChanged.disconnect(self.onCurrentMapViewLayerChanged)
            mapView.layersRemoved.disconnect(self.removeUnrequiredProjectLayers)

            self._updateGrid()
            self.sigMapViewsChanged.emit()
            self.sigMapViewRemoved.emit(mapView)
        return mapView

    def project(self) -> EOTimeSeriesViewerProject:
        return self.mProject

    def mapViews(self) -> List[MapView]:
        """
        Returns a list of all MapViews
        :return: [list-of-MapViews]
        """
        return self.mMapViews[:]

    def setSyncWithQGISMapCanvas(self, b: bool):
        if not isinstance(b, bool):
            raise TypeError(f'Expected b to be bool, got {type(b).__name__}')
        self.mSyncQGISMapCanvasCenter = b

    def syncQGISCanvasCenter(self):
        if self.mSyncLock:
            return

        iface = qgis.utils.iface
        if not isinstance(iface, QgisInterface):
            return

        c = iface.mapCanvas()
        if not isinstance(c, QgsMapCanvas) or len(self.mapCanvases()) == 0:
            return

        def mapTolerance(canvas: QgsMapCanvas) -> QgsVector:
            m2p = canvas.mapSettings().mapToPixel()
            return m2p.toMapCoordinates(1, 1) - m2p.toMapCoordinates(0, 0)

        recentQGISCenter = SpatialPoint.fromMapCanvasCenter(c)
        recentEOTSVCenter = self.spatialCenter()
        if not (isinstance(recentQGISCenter, SpatialPoint) and isinstance(recentEOTSVCenter, SpatialPoint)):
            return

        if not isinstance(self.mLastQGISMapCanvasCenter, SpatialPoint):
            self.mLastQGISMapCanvasCenter = SpatialPoint.fromMapCanvasCenter(c)
        else:
            self.mLastEOTSVMapCanvasCenter = self.mLastEOTSVMapCanvasCenter.toCrs(c.mapSettings().destinationCrs())
        if not isinstance(self.mLastEOTSVMapCanvasCenter, SpatialPoint):
            self.mLastEOTSVMapCanvasCenter = self.spatialCenter()
        else:
            self.mLastEOTSVMapCanvasCenter = self.mLastEOTSVMapCanvasCenter.toCrs(self.crs())

        if not isinstance(
            self.mLastEOTSVMapCanvasCenter, SpatialPoint
        ) or not isinstance(
            self.mLastQGISMapCanvasCenter, SpatialPoint
        ):
            return

        shiftQGIS = recentQGISCenter - self.mLastQGISMapCanvasCenter
        shiftEOTSV = recentEOTSVCenter - self.mLastEOTSVMapCanvasCenter
        tolQGIS = mapTolerance(c)
        tolEOTS = mapTolerance(self.mapCanvases()[0])

        shiftedQGIS = shiftQGIS.length() > tolQGIS.length()
        shiftedEOTSV = shiftEOTSV.length() > tolEOTS.length()

        if not (shiftedEOTSV or shiftedQGIS):
            return

        self.mSyncLock = True
        if shiftedQGIS:
            # apply change to EOTSV
            self.mLastQGISMapCanvasCenter = recentQGISCenter
            newCenterEOTSV = recentQGISCenter.toCrs(self.crs())
            self.mLastEOTSVMapCanvasCenter = newCenterEOTSV
            if isinstance(newCenterEOTSV, SpatialPoint):
                self.setSpatialCenter(newCenterEOTSV)

        elif shiftedEOTSV:
            # apply change to QGIS
            self.mLastEOTSVMapCanvasCenter = recentEOTSVCenter
            newCenterQGIS = recentEOTSVCenter.toCrs(c.mapSettings().destinationCrs())
            self.mLastQGISMapCanvasCenter = newCenterQGIS
            if isinstance(newCenterQGIS, SpatialPoint):
                c.setCenter(newCenterQGIS)

        self.mSyncLock = False

    def _createMapCanvas(self, parent=None) -> MapCanvas:
        mapCanvas = MapCanvas(parent)
        mapCanvas.setVisible(False)
        mapCanvas.setProject(self.mProject)
        mapCanvas.mInfoItem.setTextFormat(self.mapTextFormat())

        # Let the grid alone provide the one-pixel gap between map viewports.
        mapCanvas.setFrameShape(QFrame.Shape.NoFrame)
        if not self.autoMapSize():
            mapCanvas.setFixedSize(self.mMapSize)
        mapCanvas.setDestinationCrs(self.crs())
        # Use the same extent for every cell before the grid assigns its geometry.
        mapCanvas.setSpatialExtent(self.mSpatialExtent)

        # activate the current map tool
        mapTools = mapCanvas.mapTools()
        mapTools.activate(self.mMapToolKey)

        # connect signals
        self._connectCanvasSignals(mapCanvas)
        return mapCanvas

    def _connectCanvasSignals(self, mapCanvas: MapCanvas):
        mapCanvas.sigSpatialExtentChanged.connect(self.setSpatialExtent)
        # mapCanvas.sigDestinationCrsChanged.connect(self.setCrs)
        mapCanvas.sigCrosshairPositionChanged.connect(self.onCrosshairPositionChanged)
        mapCanvas.sigCanvasClicked.connect(self.onCanvasClicked)
        mapCanvas.mapTools().mtCursorLocation.sigLocationRequest.connect(
            lambda crs, pt, c=mapCanvas: self.onCanvasLocationRequest(c, crs, pt))

    def _disconnectCanvasSignals(self, mapCanvas: MapCanvas):
        mapCanvas.sigSpatialExtentChanged.disconnect(self.setSpatialExtent)
        # mapCanvas.sigDestinationCrsChanged.disconnect(self.setCrs)
        mapCanvas.sigCrosshairPositionChanged.disconnect(self.onCrosshairPositionChanged)
        mapCanvas.sigCanvasClicked.disconnect(self.onCanvasClicked)
        # mapCanvas.mapTools().mtCursorLocation.sigLocationRequest.disconnect(
        #    self.sigCurrentLocationChanged)

    def onCanvasLocationRequest(self, canvas: QgsMapCanvas, crs: QgsCoordinateReferenceSystem, pt: QgsPointXY):
        self.sigCurrentLocationChanged[QgsCoordinateReferenceSystem, QgsPointXY].emit(crs, pt)
        self.sigCurrentLocationChanged[QgsCoordinateReferenceSystem, QgsPointXY, QgsMapCanvas].emit(crs, pt, canvas)

    def onCanvasClicked(self, event: QMouseEvent):
        canvas = self.sender()
        if isinstance(canvas, MapCanvas):
            self.setCurrentMapCanvas(canvas)

    def onCrosshairPositionChanged(self, spatialPoint: SpatialPoint):
        canvas = self.sender()

        if self.mCrosshairPosition != spatialPoint:
            self.setCrosshairPosition(spatialPoint)
            self.sigCrosshairPositionChanged[QgsCoordinateReferenceSystem, QgsPointXY, MapCanvas].emit(
                self.mCrosshairPosition.crs(), self.mCrosshairPosition, canvas)

    def setCurrentLayer(self, layer: QgsMapLayer):

        for mapView in self.mapViews():
            mapView.setCurrentLayer(layer)

    def setCrosshairPosition(self, spatialPoint) -> SpatialPoint:
        spatialPoint = spatialPoint.toCrs(self.crs())
        if self.mCrosshairPosition != spatialPoint:
            self.mCrosshairPosition = spatialPoint

            for canvas in self.mapCanvases():
                if not isinstance(canvas, MapCanvas):
                    raise TypeError(f'Expected canvas to be MapCanvas, got {type(canvas).__name__}')
                canvas.setCrosshairPosition(spatialPoint)

            self.sigCrosshairPositionChanged[QgsCoordinateReferenceSystem, QgsPointXY].emit(
                self.mCrosshairPosition.crs(), self.mCrosshairPosition)
        return self.crosshairPosition()

    def crosshairPosition(self) -> SpatialPoint:
        return self.mCrosshairPosition

    def _updateGrid(self):
        self.mMapRefreshTimer.stop()
        self.mGridFrame.hide()
        current = self.currentMapView()
        position = self.mCanvases[current].index(self.mCurrentMapCanvas) if current is not None else 0
        self.clearCanvasGrid()

        for iMV, mv in enumerate(self.mMapViews):
            if not isinstance(mv, MapView):
                raise TypeError(f'Expected mv to be MapView, got {type(mv).__name__}')
            frame = MapViewFrame(mv, self.mGridFrame)
            self.mGrid.addWidget(frame, iMV, 0)
            self.mViewFrames[mv] = frame
            frame.title.sigTitleDragged.connect(self._onTitleDragged)
            self.mCanvases[mv] = []
            for row in range(self.mMapViewRows):
                for col in range(self.mMapViewColumns):
                    c: MapCanvas = self._createMapCanvas()
                    if not isinstance(c, MapCanvas):
                        raise TypeError(f'Expected c to be MapCanvas, got {type(c).__name__}')
                    c.setTSD(None)
                    c.setMapView(mv)
                    frame.grid.addWidget(c, row, col)
                    c.show()
                    self.mCanvases[mv].append(c)

        self._updateMapViewTitles()
        if self.mMapViews:
            if current not in self.mMapViews:
                current = next((v for v in self.mMapViews if v.isVisible()), self.mMapViews[0])
            canvases = self.mCanvases[current]
            self.mCurrentMapCanvas = canvases[min(position, len(canvases) - 1)]
            self.mCurrentMapCanvas.setProperty(KEY_LAST_CLICKED, time.time())
        self._updateCanvasDates()
        self._updateSliderCss()
        self.mGridFrame.show()
        self.mMapRefreshTimer.start()

    def _updateLayerCache(self) -> List[MapCanvas]:
        canvases = self.findChildren(MapCanvas)
        for c in canvases:
            if not isinstance(c, MapCanvas):
                raise TypeError(f'Expected c to be MapCanvas, got {type(c).__name__}')
            self.mMapLayerCache[self._layerListKey(c)] = c.layers()
        return canvases

    def _layerListKey(self, canvas: MapCanvas) -> Tuple[MapView, TimeSeriesDate]:
        return canvas.mapView(), canvas.tsd()

    def _updateCanvasDates(self, updateLayerCache: bool = True):

        if self.mCurrentDateMode not in ['center', 'start', 'end']:
            raise ValueError('Unknown date positioning mode')

        visibleBefore = self.visibleTSDs()
        dateRangeBefore = self.currentDateRange()

        bTSDChanged = False
        if updateLayerCache:
            self._updateLayerCache()
        if not (isinstance(self.mCurrentDate, TimeSeriesDate) and isinstance(self.timeSeries(), TimeSeries)):
            for c in self.findChildren(MapCanvas):
                if not isinstance(c, MapCanvas):
                    raise TypeError(f'Expected c to be MapCanvas, got {type(c).__name__}')
                c.setTSD(None)
            bTSDChanged = True
        else:

            visible = self.timeSeries().visibleTSDs()
            nCanvases = self.mMapViewColumns * self.mMapViewRows

            i_current_date = closest_index(self.mCurrentDate, visible)

            i_visible = index_window(i_current_date, len(visible), nCanvases, self.mCurrentDateMode)
            visible = sorted([visible[i] for i in i_visible])

            # set TSD of remaining canvases to None
            while len(visible) < nCanvases:
                visible.append(None)
            for mapView in self.mapViews():

                for tsd, canvas in zip(visible, self.mCanvases[mapView]):
                    if tsd is not None and not isinstance(tsd, TimeSeriesDate):
                        raise TypeError('Expected a TimeSeriesDate or None')
                    if not isinstance(canvas, MapCanvas):
                        raise TypeError(f'Expected canvas to be MapCanvas, got {type(canvas).__name__}')
                    if canvas.tsd() != tsd:
                        canvas.setTSD(tsd)
                        key = self._layerListKey(canvas)
                        if key in self.mMapLayerCache.keys():
                            # v = self.mMapLayerCache[key]
                            canvas.setLayers(self.mMapLayerCache.pop(key))
                        bTSDChanged = True

        if bTSDChanged:
            self._updateCanvasAppearance()

        visible2 = self.visibleTSDs()
        if visible2 != visibleBefore:
            self.sigVisibleDatesChanged.emit(visible2)

        dateRange2 = self.currentDateRange()
        if dateRange2 and dateRange2 != dateRangeBefore:
            self.sigDateRangeChanged.emit(*dateRange2)

    def _freeUnusedMapLayers(self):

        layers = [lyr for lyr in self.mProject.mapLayers().values() if has_sensor_id(lyr)]
        needed = self.usedLayers()
        toRemove = [lyr for lyr in layers if has_sensor_id(lyr) and lyr not in needed]

        # remove layers from MapLayerCache and MapLayerStore
        for mv in self.mMapLayerCache.keys():
            layers = [lyr for lyr in self.mMapLayerCache[mv] if lyr not in toRemove]
            self.mMapLayerCache[mv] = layers
        self.mProject.removeMapLayers(toRemove)

    def _updateCrosshair(self, mapView=None):

        if isinstance(mapView, MapView):
            mapViews = [mapView]
        else:
            mapViews = self.mapViews()

        for mapView in mapViews:
            if not isinstance(mapView, MapView):
                raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
            style = mapView.crosshairStyle()
            if not isinstance(style, CrosshairStyle):
                raise TypeError(f'Expected style to be CrosshairStyle, got {type(style).__name__}')

            for canvas in self.mCanvases[mapView]:
                if not isinstance(canvas, MapCanvas):
                    raise TypeError(f'Expected canvas to be MapCanvas, got {type(canvas).__name__}')

                item = canvas.mCrosshairItem
                item.setVisibility(style.mShow)
                if not isinstance(item, CrosshairMapCanvasItem):
                    raise TypeError(f'Expected item to be CrosshairMapCanvasItem, got {type(item).__name__}')
                item.setCrosshairStyle(style)
                # canvas.addToRefreshPipeLine(MapCanvas.Command.UpdateMapItems)

    def _updateCanvasAppearance(self, mapView: Optional[MapView] = None):

        if isinstance(mapView, MapView):
            mapViews = [mapView]
        else:
            mapViews = self.mapViews()

        for mapView in mapViews:
            if not isinstance(mapView, MapView):
                raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
            self.mViewFrames[mapView].setVisible(mapView.isVisible())
            bg = mapView.mapBackgroundColor()
            tf = mapView.mapTextFormat()

            infoItemVisible: bool = mapView.optionShowInfoExpression.isChecked()

            for canvas in self.mCanvases[mapView]:
                if not isinstance(canvas, MapCanvas):
                    raise TypeError(f'Expected canvas to be MapCanvas, got {type(canvas).__name__}')
                canvas.updateScope()

                infoItem: MapCanvasInfoItem = canvas.infoItem()
                infoItem.setTextFormat(tf)
                infoItem.setVisible(infoItemVisible)

                expr = QgsExpression(mapView.mapInfoExpression())

                errorText = ''
                infoText = None
                if isinstance(expr, QgsExpression) and expr.expression() != '':
                    # context = QgsExpressionContext([QgsExpressionContextScope(canvas.expressionContextScope())])
                    context: QgsExpressionContext = QgsExpressionContext()
                    context.appendScope(QgsExpressionContextUtils.globalScope())
                    context.appendScope(QgsExpressionContextScope(canvas.expressionContextScope()))

                    if expr.isValid():
                        expr2 = QgsExpression(expr)
                        infoText = expr2.evaluate(context)
                        if expr2.hasEvalError():
                            errorText += expr2.evalErrorString()
                    else:
                        errorText += expr.parserErrorString()

                infoItem.setInfoText(infoText)

                # canvas.addToRefreshPipeLine(MapCanvas.Command.UpdateMapItems)
                if canvas.canvasColor() != bg:
                    canvas.setCanvasColor(bg)
                    # canvas.addToRefreshPipeLine(mapView.mapBackgroundColor())

                canvas.refresh()
                if errorText != '':
                    logger.debug(errorText)

            mapView.setInfoExpressionError(errorText)

    def dragEnterEvent(self, event: QDragEnterEvent):
        """
        Handle drag enter events for file drops
        """
        md: QMimeData = event.mimeData()
        if md.hasUrls():
            # Check if any URLs are local files
            for url in md.urls():
                if isinstance(url, QUrl) and url.isLocalFile():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent):
        """
        Handle drag move events for file drops
        """
        md: QMimeData = event.mimeData()
        if md.hasUrls():
            for url in md.urls():
                if isinstance(url, QUrl) and url.isLocalFile():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent):
        """
        Handle drop events for external files.
        Emits sigFilesDropped with a list of file paths.
        """
        md: QMimeData = event.mimeData()
        local_files = []

        if md.hasUrls():
            for url in md.urls():
                if isinstance(url, QUrl) and url.isLocalFile():
                    path = Path(url.toLocalFile())
                    local_files.append(path)

        if len(local_files) > 0:
            event.acceptProposedAction()
            self.sigFilesDropped.emit(local_files)
        else:
            event.ignore()


class BlockExtentChange(object):
    """
    Signal blocker for arbitrary number of QObjects
    """

    def __init__(self, mapWidget: MapWidget):
        if not isinstance(mapWidget, MapWidget):
            raise TypeError(f'Expected mapWidget to be MapWidget, got {type(mapWidget).__name__}')
        self.mMapWidget = mapWidget

    def __enter__(self):
        self.mMapWidget.mBlockExtentChange = True

    def __exit__(self, exc_type, exc_value, tb):
        self.mMapWidget.mBlockExtentChange = False


class MapViewDock(QgsDockWidget):
    # sigMapViewAdded = pyqtSignal(MapView)
    # sigMapViewRemoved = pyqtSignal(MapView)
    sigShowProfiles = pyqtSignal(SpatialPoint, MapCanvas, str)

    sigMapCanvasColorChanged = pyqtSignal(QColor)
    sigMapCanvasTextFormatChanged = pyqtSignal(QgsTextFormat)
    sigSpatialExtentChanged = pyqtSignal(SpatialExtent)
    sigCrsChanged = pyqtSignal(QgsCoordinateReferenceSystem)
    sigMapSizeChanged = pyqtSignal(QSize)
    sigMapsPerMapViewChanged = pyqtSignal(int, int)
    sigMapTextFormatChanged = pyqtSignal(QgsTextFormat)

    def __init__(self, parent=None):
        super(MapViewDock, self).__init__(parent)
        loadUi(DIR_UI / 'mapviewdock.ui', self)

        self.sbMapViewColumns: QSpinBox
        self.sbMapViewRows: QSpinBox
        self.baseTitle = self.windowTitle()

        self.btnAddMapView.setDefaultAction(self.actionAddMapView)
        self.btnRemoveMapView.setDefaultAction(self.actionRemoveMapView)
        self.btnMutuallyExclusiveMapViews.setDefaultAction(self.optionMutuallyExclusiveMapViews)

        self.actionNextMapView.setShortcuts([QKeySequence(QKeySequence.StandardKey.MoveToNextPage),
                                             QKeySequence('Alt+S')])

        self.actionPreviousMapView.setShortcuts([QKeySequence(QKeySequence.StandardKey.MoveToPreviousPage),
                                                 QKeySequence('Alt+W')])

        self.actionNextMapView.triggered.connect(self.onNextMapView)
        self.actionPreviousMapView.triggered.connect(self.onPreviousMapView)

        self.btnNextMapView.setDefaultAction(self.actionNextMapView)
        self.btnPreviousMapView.setDefaultAction(self.actionPreviousMapView)

        self.btnCrs: QgsProjectionSelectionWidget
        self.btnCrs.setOptionVisible(QgsProjectionSelectionWidget.CrsOption.LayerCrs, True)
        self.btnCrs.setOptionVisible(QgsProjectionSelectionWidget.CrsOption.ProjectCrs, True)
        self.btnCrs.setOptionVisible(QgsProjectionSelectionWidget.CrsOption.CurrentCrs, True)
        self.btnCrs.setOptionVisible(QgsProjectionSelectionWidget.CrsOption.DefaultCrs, True)
        self.btnCrs.setOptionVisible(QgsProjectionSelectionWidget.CrsOption.RecentCrs, True)
        # self.btnCrs.setOptionVisible(QgsProjectionSelectionWidget.CrsNotSet, True)

        self.btnCrs.crsChanged.connect(self.sigCrsChanged)
        self.btnMapCanvasColor.colorChanged.connect(
            lambda c: setFontButtonPreviewBackgroundColor(c, self.btnTextFormat))
        self.btnMapCanvasColor.colorChanged.connect(self.sigMapCanvasColorChanged.emit)
        setFontButtonPreviewBackgroundColor(self.btnMapCanvasColor.color(), self.btnTextFormat)

        self.btnTextFormat.changed.connect(lambda *args: self.sigMapTextFormatChanged.emit(self.mapTextFormat()))
        self.btnApplySizeChanges.clicked.connect(self.onApplyButtonClicked)
        self.checkBoxAutoMapSize.toggled.connect(self._updateMapSizeControls)
        self.checkBoxKeepSubsetAspectRatio.toggled.connect(self._updateMapSizeControls)
        self._updateMapSizeControls()

        self.comboTitleVisibility.addItem(self.tr('Always'), MapViewTitleVisibility.Always)
        self.comboTitleVisibility.addItem(self.tr('Multiple views only'), MapViewTitleVisibility.Multiple)
        self.comboTitleVisibility.addItem(self.tr('Never'), MapViewTitleVisibility.Never)
        self.comboTitlePosition.addItem(self.tr('Left (vertical)'), MapViewTitlePosition.Left)
        self.comboTitlePosition.addItem(self.tr('Top (horizontal)'), MapViewTitlePosition.Top)

        self.toolBox.currentChanged.connect(self.onToolboxIndexChanged)

        self.spinBoxMapSizeX.valueChanged.connect(lambda: self.onMapSizeChanged('X'))
        self.spinBoxMapSizeY.valueChanged.connect(lambda: self.onMapSizeChanged('Y'))
        self.mLastMapSize = self.mapSize()
        # self.mLastMapViewColumns: int = self.sbMapViewColumns.value()
        # self.mLastMapViewRows: int = self.sbMapViewRows.value()

        self.mMapWidget: Optional[MapWidget] = None

    def exclusiveMapViewVisibility(self) -> bool:
        return self.optionMutuallyExclusiveMapViews.isChecked()

    def onNextMapView(self):
        mapViews = self.toolBoxMapViews()
        if len(mapViews) > 1:
            current = self.currentMapView()
            i = mapViews.index(current) + 1
            if i >= len(mapViews):
                i = 0
            self.setCurrentMapView(mapViews[i])

    def onPreviousMapView(self):
        mapViews = self.toolBoxMapViews()
        if len(mapViews) > 1:
            current = self.currentMapView()
            i = mapViews.index(current) - 1
            if i < 0:
                i = len(mapViews) - 1
            self.setCurrentMapView(mapViews[i])

    def _updateMapSizeControls(self):
        fixed = not self.checkBoxAutoMapSize.isChecked()
        self.spinBoxMapSizeX.setEnabled(fixed)
        self.checkBoxKeepSubsetAspectRatio.setEnabled(fixed)
        self.spinBoxMapSizeY.setEnabled(fixed and not self.checkBoxKeepSubsetAspectRatio.isChecked())

    def onApplyButtonClicked(self):
        if not self.checkBoxAutoMapSize.isChecked():
            self.sigMapSizeChanged.emit(self.mapSize())
        self.sigMapsPerMapViewChanged.emit(self.sbMapViewColumns.value(), self.sbMapViewRows.value())

    def setMapWidget(self, mw: MapWidget) -> MapWidget:
        """
        Connects this MapViewDock with a MapWidget
        :param mw: MapWidget
        :return:
        """
        if not isinstance(mw, MapWidget):
            raise TypeError(f'Expected mw to be MapWidget, got {type(mw).__name__}')

        self.mMapWidget = mw

        self.btnCrs.setCrs(mw.crs())
        self.sigCrsChanged.connect(mw.setCrs)
        mw.sigCrsChanged.connect(self.setCrs)

        self.setMapSize(mw.mapSize())
        self.setMapsPerMapView(*mw.mapsPerMapView())
        self.checkBoxAutoMapSize.setChecked(mw.autoMapSize())
        self.checkBoxAutoMapSize.toggled.connect(mw.setAutoMapSize)
        mw.sigAutoMapSizeChanged.connect(self.checkBoxAutoMapSize.setChecked)
        self._syncTitleControls()
        self.comboTitleVisibility.currentIndexChanged.connect(
            lambda: mw.setMapViewTitleVisibility(self.comboTitleVisibility.currentData()))
        self.comboTitlePosition.currentIndexChanged.connect(
            lambda: mw.setMapViewTitlePosition(self.comboTitlePosition.currentData()))
        mw.sigMapViewTitleSettingsChanged.connect(self._syncTitleControls)
        self.sigMapSizeChanged.connect(mw.setMapSize)
        mw.sigMapSizeChanged.connect(self.setMapSize)

        self.sigMapTextFormatChanged.connect(mw.setMapTextFormat)
        mw.sigMapTextFormatChanged.connect(self.setMapTextFormat)

        self.sigMapsPerMapViewChanged.connect(mw.setMapsPerMapView)
        mw.sigMapsPerMapViewChanged.connect(self.setMapsPerMapView)

        mw.sigMapViewAdded.connect(self.addMapView)
        mw.sigMapViewRemoved.connect(self.removeMapView)

        mw.sigMapViewMoved.connect(self._moveMapView)
        mw.sigMapViewActivated.connect(self.toolBox.setCurrentWidget)
        with QSignalBlocker(self.toolBox):
            for mapView in mw.mapViews():
                self.addMapView(mapView)
            if mw.currentMapView() is not None:
                self.toolBox.setCurrentWidget(mw.currentMapView())
        self.onToolboxIndexChanged()

        self.actionAddMapView.triggered.connect(mw.createMapView)
        self.actionRemoveMapView.triggered.connect(lambda *args, _mw=mw: _mw.removeMapView(self.currentMapView()))

        return self.mMapWidget

    def mapWidget(self) -> MapWidget:
        """
        Returns the connected MapWidget
        :return: MapWidget
        """
        return self.mMapWidget

    def _syncTitleControls(self):
        visibility = self.mMapWidget.mapViewTitleVisibility()
        position = self.mMapWidget.mapViewTitlePosition()
        with QSignalBlocker(self.comboTitleVisibility), QSignalBlocker(self.comboTitlePosition):
            self.comboTitleVisibility.setCurrentIndex(self.comboTitleVisibility.findData(visibility))
            self.comboTitlePosition.setCurrentIndex(self.comboTitlePosition.findData(position))
        self.comboTitlePosition.setEnabled(visibility != MapViewTitleVisibility.Never)

    def _moveMapView(self, view: MapView, index: int):
        current = self.toolBox.currentWidget()
        with QSignalBlocker(self.toolBox):
            self.toolBox.removeItem(self.toolBox.indexOf(view))
            # Map Properties occupies the first page.
            self.toolBox.insertItem(index + 1, view, view.title())
            self.toolBox.setCurrentWidget(current)
        for item in self.toolBoxMapViews():
            self.onMapViewUpdated(item)

    def toolBoxMapViews(self) -> List[MapView]:
        """
        Returns the defined MapViews that have been added to the toolBox
        :return: [list-of-MapViews]
        """
        if not isinstance(self.toolBox, QToolBox):
            raise TypeError('Expected self.toolBox to be QToolBox')
        mapViews = []
        for i in range(self.toolBox.count()):
            item = self.toolBox.widget(i)
            if isinstance(item, MapView):
                mapViews.append(item)
        return mapViews

    # def mapCanvases(self) -> list:
    #    """
    #    Returns all MapCanvases from all MapViews
    #    :return: [list-of-MapCanvases]
    #    """
    #
    #    maps = []
    #    for mapView in self.mapViews():
    #        maps.extend(mapView.mapCanvases())
    #    return maps

    def setCrs(self, crs: QgsCoordinateReferenceSystem):
        if isinstance(crs, QgsCoordinateReferenceSystem):
            old = self.btnCrs.crs()
            if old != crs:
                self.btnCrs.setCrs(crs)
                self.btnCrs.setLayerCrs(crs)

    def setMapsPerMapView(self, cols: int, rows: int):
        if cols <= 0:
            raise ValueError('Column count must be positive')
        if rows <= 0:
            raise ValueError('Row count must be positive')

        if self.sbMapViewColumns.value() != cols:
            self.sbMapViewColumns.setValue(cols)
        if self.sbMapViewRows.value() != rows:
            self.sbMapViewRows.setValue(rows)

    def setMapTextFormat(self, textFormat: QgsTextFormat):
        if isinstance(textFormat, QgsTextFormat):
            textFormat = QgsTextFormat(textFormat)
            textFormat.setPreviewBackgroundColor(self.btnMapCanvasColor.color())
            if not equalTextFormats(textFormat, self.mapTextFormat()):
                self.btnTextFormat.setTextFormat(textFormat)

    def mapTextFormat(self) -> QgsTextFormat:
        return self.btnTextFormat.textFormat()

    def setMapSize(self, size):
        if not isinstance(size, QSize):
            raise TypeError(f'Expected size to be QSize, got {type(size).__name__}')
        for spin, value in [(self.spinBoxMapSizeX, size.width()), (self.spinBoxMapSizeY, size.height())]:
            blocked = spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(blocked)
        self.mLastMapSize = self.mapSize()

    def onMapSizeChanged(self, dim):
        if dim == 'X' and self.checkBoxKeepSubsetAspectRatio.isChecked():
            ratio = self.mLastMapSize.height() / self.mLastMapSize.width()
            self.spinBoxMapSizeY.setValue(round(self.spinBoxMapSizeX.value() * ratio))
        self.mLastMapSize = self.mapSize()

    def mapSize(self) -> QSize:
        return QSize(self.spinBoxMapSizeX.value(),
                     self.spinBoxMapSizeY.value())

    def dummySlot(self):
        # s = ""
        pass

    def onMapViewsRemoved(self, mapViews):

        for mapView in mapViews:
            idx = self.stackedWidget.indexOf(mapView.ui)
            if idx >= 0:
                self.stackedWidget.removeWidget(mapView.ui)
                mapView.ui.close()
            # else:
            #     s = ""

        self.actionRemoveMapView.setEnabled(len(self.mMapViews) > 0)

    def mapBackgroundColor(self) -> QColor:
        """
        Returns the map canvas background color
        :return: QColor
        """
        return self.btnMapCanvasColor.color()

    def setMapBackgroundColor(self, color: QColor):
        """
        Sets the MapCanvas background color
        :param color: QColor
        """
        if color != self.mapBackgroundColor():
            self.btnMapCanvasColor.setColor(color)

    def setMapTextColor(self, color: QColor):
        """
        Sets the map text color
        :param color: QColor
        :return: QColor
        """
        if color != self.mapTextColor():
            self.btnMapTextColor.setColor(color)
        return self.mapTextColor()

    def mapTextColor(self) -> QColor:
        """
        Returns the map text color.
        :return: QColor
        """
        return self.btnMapTextColor.color()

    def onMapViewsAdded(self, mapViews):
        nextShown = None
        for mapView in mapViews:
            mapView.sigTitleChanged.connect(self.updateTitle)
            self.stackedWidget.addWidget(mapView.ui)
            if nextShown is None:
                nextShown = mapView

            # contents = mapView.ui.scrollAreaWidgetContents
            # size = contents.size()
            # hint = contents.sizeHint()
            # mapView.ui.scrollArea.update()
            # s = ""
            # setMinimumSize(mapView.ui.scrollAreaWidgetContents.sizeHint())
            # hint = contents.sizeHint()
            # contents.setMinimumSize(hint)
        if isinstance(nextShown, MapView):
            self.setCurrentMapView(nextShown)

        for mapView in mapViews:
            self.sigMapViewAdded.emit(mapView)

    def updateButtons(self, *args):
        b = len(self.mMapViews) > 0
        self.actionRemoveMapView.setEnabled(b)
        self.actionApplyStyles.setEnabled(b)
        self.actionHighlightMapView.setEnabled(b)

    def onInfoOptionToggled(self):

        self.sigMapInfoChanged.emit()
        # s = ""

    def addMapView(self, mapView: MapView):
        """
        Adds a MapView
        :param mapView: MapView
        """
        if not isinstance(mapView, MapView):
            raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
        if mapView not in self.toolBoxMapViews():
            mapView.sigTitleChanged.connect(lambda *args, mv=mapView: self.onMapViewUpdated(mv))
            # mapView.sigVisibilityChanged.connect(lambda *args, mv=mapView: self.onMapViewUpdated(mv))
            mapView.sigCanvasAppearanceChanged.connect(lambda *args, mv=mapView: self.onMapViewUpdated(mv))
            self.sigMapCanvasColorChanged.connect(mapView.setMapBackgroundColor)
            self.sigMapCanvasTextFormatChanged.connect(mapView.setMapTextFormat)
            i = self.toolBox.addItem(mapView, mapView.windowIcon(), mapView.title())
            self.toolBox.setCurrentIndex(i)
            self.onMapViewUpdated(mapView)

            if len(self.toolBoxMapViews()) == 1:
                self.setMapTextFormat(mapView.mapTextFormat())

            # self.sigMapViewAdded.emit(mapView)

    def onToolboxIndexChanged(self):

        view = self.toolBox.currentWidget()
        self.actionRemoveMapView.setEnabled(isinstance(view, MapView))
        if isinstance(view, MapView) and self.mMapWidget is not None and view != self.mMapWidget.currentMapView():
            self.mMapWidget.setCurrentMapView(view)

    def onMapViewUpdated(self, mapView: MapView):
        """
        Handles updates that react on MapView changes
        :param mapView: MapView to make the update for
        """
        numMV = 0
        for i in range(self.toolBox.count()):
            item = self.toolBox.widget(i)
            if isinstance(item, MapView):
                numMV += 1
            if item == mapView:

                if mapView.isVisible():
                    icon = QIcon(":/eotimeseriesviewer/icons/mapview.svg")
                else:
                    icon = QIcon(":/eotimeseriesviewer/icons/mapviewHidden.svg")

                self.toolBox.setItemIcon(i, icon)
                self.toolBox.setItemText(i, 'Map View {} "{}"'.format(numMV, mapView.title()))
                break

    def removeMapView(self, mapView: MapView) -> MapView:
        """
        Removes a MapView
        :param mapView: MapView
        :return: MapView
        """
        if mapView in self.toolBoxMapViews():
            with QSignalBlocker(self.toolBox):
                self.toolBox.removeItem(self.toolBox.indexOf(mapView))
                mapView.close()
                if self.mMapWidget.currentMapView() is not None:
                    self.toolBox.setCurrentWidget(self.mMapWidget.currentMapView())
            for item in self.toolBoxMapViews():
                self.onMapViewUpdated(item)
            self.onToolboxIndexChanged()
        return mapView

    def __len__(self) -> int:
        """
        Returns the number of MapViews
        :return: int
        """
        return len(self.toolBoxMapViews())

    def __iter__(self):
        """
        Provides an iterator over all MapViews
        :return:
        """
        return iter(self.toolBoxMapViews())

    def __getitem__(self, slice):
        return self.toolBoxMapViews()[slice]

    def __contains__(self, mapView):
        return mapView in self.toolBoxMapViews()

    def index(self, mapView):
        if not isinstance(mapView, MapView):
            raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
        return self.toolBoxMapViews().index(mapView)

    def applyStyles(self):
        for mapView in self.mMapViews:
            mapView.applyStyles()

    def setCrosshairStyle(self, crosshairStyle):
        for mapView in self.mMapViews:
            mapView.setCrosshairStyle(crosshairStyle)

    def setShowCrosshair(self, b):
        for mapView in self.mMapViews:
            mapView.setCrosshairVisibility(b)

    def setCurrentMapView(self, mapView):
        if not isinstance(mapView, MapView):
            raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
        if mapView not in self.toolBoxMapViews():
            raise ValueError('Map view is missing from the toolbox')

        if self.exclusiveMapViewVisibility():
            for mv in self.toolBoxMapViews():
                mv.setVisibility(mv == mapView)
        self.toolBox.setCurrentWidget(mapView)
        self.updateTitle()

    def updateTitle(self, *args):
        # self.btnToggleMapViewVisibility.setChecked(mapView)
        mapView = self.currentMapView()
        if isinstance(mapView, MapView):
            title = '{} | {}'.format(self.baseTitle, mapView.title())
        else:
            title = self.baseTitle
        self.setWindowTitle(title)

    def currentMapView(self) -> Optional[MapView]:
        w = self.toolBox.currentWidget()
        if isinstance(w, MapView):
            return w
        if self.mMapWidget is not None:
            return self.mMapWidget.currentMapView()
        return None
