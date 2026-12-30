# -*- coding: utf-8 -*-
"""
/***************************************************************************
                              EO Time Series Viewer
                              -------------------
        begin                : 2017-08-04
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
import logging
import os
import sys
import weakref
from itertools import chain
from typing import Dict, List, Optional, Tuple, Union

import numpy as np
import pyqtgraph as pg
from pyqtgraph import mkBrush, mkPen, SignalProxy
from qgis.PyQt.QtCore import QMetaObject
from qgis.PyQt.QtCore import pyqtSignal, QAbstractItemModel, QDateTime, QItemSelectionModel, QModelIndex, QObject, \
    QPoint, Qt
from qgis.PyQt.QtGui import QColor, QPen
from qgis.PyQt.QtWidgets import QAction, QMenu, QProgressBar, QSlider, QTableView, QToolButton, QWidgetAction
from qgis.core import (QgsApplication, QgsCoordinateTransform, QgsExpression, QgsExpressionContext,
                       QgsExpressionContextUtils, QgsFeature, QgsFeatureRequest, QgsField, QgsFields, QgsGeometry,
                       QgsMapLayer, QgsPointXY, QgsProject, QgsTaskManager, QgsVectorLayer, QgsVectorLayerUtils)
from qgis.gui import QgsDockWidget, QgsFilterLineEdit

from eotimeseriesviewer import DIR_UI
from eotimeseriesviewer.timeseries.timeseries import TimeSeries
from .datetimeplot import DateTimePlotDataItem, DateTimePlotWidget
from .export import SaveTemporalProfilesDialog
from .plotsettings import PlotSettingsProxyModel, PlotSettingsTreeModel, PlotSettingsTreeView, \
    PlotSettingsTreeViewDelegate, TPVisGroup
from .temporalprofile import LoadTemporalProfileTask, TemporalProfileUtils
from ..qgispluginsupport.qps.plotstyling.plotstyling import PlotStyle
from ..qgispluginsupport.qps.signalproxy import SignalProxyUndecorated
from ..qgispluginsupport.qps.utils import loadUi, SpatialPoint
from ..qgispluginsupport.qps.vectorlayertools import VectorLayerTools
from ..sensors import SensorInstrument
from ..utils import addFeatures, doEdit

logger = logging.getLogger(__name__)
DEBUG = False
OPENGL_AVAILABLE = False
ENABLE_OPENGL = False

try:
    __import__('OpenGL')

    OPENGL_AVAILABLE = True

except ModuleNotFoundError as ex:
    print('unable to import OpenGL based packages:\n{}'.format(ex))


def getTextColorWithContrast(c):
    if not isinstance(c, QColor):
        raise TypeError(f'Expected c to be QColor, got {type(c).__name__}')
    if c.lightness() < 0.5:
        return QColor('white')
    else:
        return QColor('black')


def selectedModelIndices(tableView):
    if not isinstance(tableView, QTableView):
        raise TypeError(f'Expected tableView to be QTableView, got {type(tableView).__name__}')
    result = {}

    sm = tableView.selectionModel()
    m = tableView.model()
    if isinstance(sm, QItemSelectionModel) and isinstance(m, QAbstractItemModel):
        for idx in sm.selectedIndexes():
            if not isinstance(idx, QModelIndex):
                raise TypeError(f'Expected idx to be QModelIndex, got {type(idx).__name__}')
            if idx.row() not in result.keys():
                result[idx.row()] = idx
    return result.values()


class _SensorPoints(pg.PlotDataItem):
    def __init__(self, *args, **kwds):
        super(_SensorPoints, self).__init__(*args, **kwds)
        # menu creation is deferred because it is expensive and often
        # the user will never see the menu anyway.
        self.menu = None

    def boundingRect(self):
        return super(_SensorPoints, self).boundingRect()

    def paint(self, p, *args):
        super(_SensorPoints, self).paint(p, *args)

    # On right-click, raise the context menu
    def mouseClickEvent(self, ev):
        if ev.button() == Qt.MouseButton.RightButton:
            if self.raiseContextMenu(ev):
                ev.accept()

    def raiseContextMenu(self, ev):
        menu = self.getContextMenus()

        # Let the scene add on to the end of our context menu
        # (this is optional)
        menu = self.scene().addParentContextMenus(self, menu, ev)

        pos = ev.screenPos()
        menu.popup(QPoint(pos.x(), pos.y()))
        return True

    # This method will be called when this item's _children_ want to raise
    # a context menu that includes their parents' menus.
    def getContextMenus(self, event=None):
        if self.menu is None:
            self.menu = QMenu()
            self.menu.setTitle(self.name() + " options..")

            green = QAction("Turn green", self.menu)
            green.triggered.connect(self.setGreen)
            self.menu.addAction(green)
            self.menu.green = green

            blue = QAction("Turn blue", self.menu)
            blue.triggered.connect(self.setBlue)
            self.menu.addAction(blue)
            self.menu.green = blue

            alpha = QWidgetAction(self.menu)
            alphaSlider = QSlider()
            alphaSlider.setOrientation(Qt.Orientation.Horizontal)
            alphaSlider.setMaximum(255)
            alphaSlider.setValue(255)
            alphaSlider.valueChanged.connect(self.setAlpha)
            alpha.setDefaultWidget(alphaSlider)
            self.menu.addAction(alpha)
            self.menu.alpha = alpha
            self.menu.alphaSlider = alphaSlider
        return self.menu


class TemporalProfileVisualization(QObject):
    loadingProgress = pyqtSignal(float)
    moveToDate = pyqtSignal(QDateTime, str)
    featureSelectionChanged = pyqtSignal(dict)
    candidatesChanged = pyqtSignal()

    def __init__(self,
                 treeView: PlotSettingsTreeView,
                 plotWidget: DateTimePlotWidget,
                 *args, **kwds):
        super().__init__(*args, **kwds)

        self.mTreeView = treeView
        self.mPlotWidget = plotWidget
        self.mPlotWidget.plotItem.vb.moveToDate.connect(self.moveToDate)
        self.mPlotWidget.sigMapDateRequest.connect(self.moveToDate)
        self.mPlotWidget.sigSelectFeatures.connect(self.onSelectFeatures)
        # plotWidget.setBackground('white')
        self.mPreUpdateTasks = list()

        # self.mLayerConnections: List[QgsVectorLayer] = []
        self.mLayerConnectionSignalProxys: Dict[str, List[Union[SignalProxy, QMetaObject.Connection]]] = dict()

        self.mModel = PlotSettingsTreeModel()
        self.mModel.setPlotWidget(self.mPlotWidget)
        self.mModel.itemChanged.connect(self.updatePlotIfChanged)
        self.mModel.updateLayerRequest.connect(self.updateLayerConnections)

        # settingsActions = [
        #     self.mPlotWidget.dateTimeViewBox().mActionShowMapViewRange,
        #     self.mPlotWidget.dateTimeViewBox().mActionShowCrosshair,
        #     self.mPlotWidget.dateTimeViewBox().mActionShowCursorValues,
        # ]
        # for a in settingsActions:
        #    self.mModel.mSettingsNode.createActionItem(a)

        self.mProxyModel = PlotSettingsProxyModel()
        self.mProxyModel.setSourceModel(self.mModel)
        self.mTreeView.setModel(self.mProxyModel)
        self.mDelegate = PlotSettingsTreeViewDelegate(self.mTreeView)
        self.mTreeView.setItemDelegate(self.mDelegate)

        self.mLastStyle: dict = dict()
        self.mLastSettings: dict = dict()
        self.mTasks: List[LoadTemporalProfileTask] = list()
        self.mIsInitialized: bool = False

        self.mProfileCandidates: Dict[Tuple[str, str], List[int]] = dict()

        self.mSelectedFeatures: Dict[str, List[int]] = dict()

        self.mShowSelectedOnly = False

    def flushSignals(self):
        """
        Flush task and signals. Useful for debugging and testing.
        """
        # for task in self.mTasks:
        #    task.flushSignals()
        for proxySignals in self.mLayerConnectionSignalProxys.values():
            for proxySignal in proxySignals:
                if isinstance(proxySignal, SignalProxy):
                    proxySignal.flush()
        # s = ""

    def removeAllLayerConnections(self):
        for lid in list(self.mLayerConnectionSignalProxys.keys()):
            self.removeLayerConnection(lid)

    def removeLayerConnection(self, lid: Union[QgsMapLayer, str]):
        if isinstance(lid, QgsMapLayer):
            lid = lid.id()

        if lid in self.mLayerConnectionSignalProxys:
            # print(f'Remove {len(self.mLayerConnectionSignalProxys[lid])} connections to {lid}')
            for proxy in self.mLayerConnectionSignalProxys[lid]:
                if isinstance(proxy, pg.SignalProxy):
                    proxy.disconnect()
                    proxy.deleteLater()
                elif isinstance(proxy, Tuple):
                    s1, s2 = proxy
                    s1.disconnect(s2)
                elif isinstance(proxy, QMetaObject.Connection):
                    QObject.disconnect(proxy)

            self.mLayerConnectionSignalProxys.pop(lid)

        # to_remove = [l for l in self.mLayerConnections if l.id() == lid]

        # for l in to_remove:
        #    self.mLayerConnections.remove(l)

    def updateLayerConnections(self):
        """
        Updates the signal-slot connections for all layers used in
        the visualization.
        """
        old_lids = list(self.mLayerConnectionSignalProxys.keys())
        layers = self.mModel.layers()
        new_lids = [layer.id() for layer in layers]

        for lyr in layers:
            lid = lyr.id()
            if lid not in self.mLayerConnectionSignalProxys:
                # register signals
                rl = 60

                def on_layer_deleted(*args, layer_id=lid, ref=weakref.ref(self)):
                    if (vis := ref()) is not None:
                        vis.removeLayerConnection(layer_id)

                proxies = [
                    lyr.willBeDeleted.connect(on_layer_deleted),
                    # lyr.attributeValueChanged.connect(lambda *args: self.updatePlot()),
                    # lyr.selectionChanged.connect(lambda *args: self.onLayerFeatureSelectionChanged()),
                    # lyr.selectionChanged.connect(lambda *args: self.updatePlot()),
                    # lyr.featureAdded.connect(lambda *args: self.updatePlot()),
                    # lyr.featureDeleted.connect(lambda *args: self.updatePlot()),
                    # lyr.rendererChanged.connect(lambda *args: self.updatePlot()),
                    SignalProxy(lyr.attributeValueChanged, rateLimit=rl, slot=lambda *args: self.updatePlot()),
                    SignalProxyUndecorated(lyr.selectionChanged, rateLimit=rl,
                                           slot=self.onLayerFeatureSelectionChanged),
                    SignalProxyUndecorated(lyr.selectionChanged, rateLimit=rl, slot=lambda: self.updatePlot()),
                    SignalProxyUndecorated(lyr.featureAdded, rateLimit=rl, slot=lambda: self.updatePlot()),
                    SignalProxyUndecorated(lyr.featureDeleted, rateLimit=rl, slot=lambda: self.updatePlot()),
                    SignalProxyUndecorated(lyr.rendererChanged, rateLimit=rl, slot=lambda: self.updatePlot()),

                ]
                self.mLayerConnectionSignalProxys[lid] = proxies

        for lid in old_lids:
            if lid not in new_lids:
                self.removeLayerConnection(lid)
        if old_lids != new_lids:
            self.updatePlotIfChanged()

    def setShowSelectedOnly(self, show: bool):
        update = self.mShowSelectedOnly != show
        self.mShowSelectedOnly = show

        if update:
            self.updatePlot()

    def showSelectedOnly(self) -> bool:
        return self.mShowSelectedOnly

    def hasCandidates(self) -> bool:
        return len(self.mProfileCandidates) > 0

    def acceptCandidates(self):
        if len(self.mProfileCandidates) > 0:
            self.mProfileCandidates.clear()
            self.updatePlot()
            self.candidatesChanged.emit()

    def profileCandidates(self) -> Dict[Tuple[str, str], List[int]]:
        return self.mProfileCandidates

    def layers(self) -> List[QgsVectorLayer]:
        """
        Returns all vector layers that are used in the visualization
        """
        results = []
        for vis in self.mModel.visualizations():
            lyr = vis.layer()
            if lyr not in results:
                results.append(lyr)
        return results

    def layerFields(self) -> List[Tuple[QgsVectorLayer, str]]:
        """
        Returns a list with all layers and field names which are used in
        profile visualizations
        :return:
        """
        results = []
        for vis in self.mModel.visualizations():
            lyr = vis.layer()
            field = vis.field()

            if TemporalProfileUtils.isProfileLayer(lyr) and field in lyr.fields().names():
                results.append((lyr, field))

        return results

    def loadTemporalProfile(self,
                            point: SpatialPoint,
                            run_async: bool = True,
                            layer: Optional[QgsVectorLayer] = None,
                            field: Optional[Union[str, QgsField]] = None) -> bool:
        """
        Starts the loading of a new temporal profile
        :param field: the field to add the temporal profile. Must be a temporal profile field
        :param layer: the QgsVectorLayer to add new temporal profile
        :param point: SpatialPoint
        :param run_async: bool, set True (default) to load the temporal profile using the QgsTaskManager
        :return: bool, True, if loading was started.
        """
        if not isinstance(point, SpatialPoint):
            raise TypeError(f'Expected point to be SpatialPoint, got {type(point).__name__}')

        ts: TimeSeries = self.timeSeries()
        if not isinstance(ts, TimeSeries):
            return False

        # generalSettings = self.mModel.mSettingsNode.settingsMap()

        if not isinstance(layer, QgsVectorLayer):
            for (lyr, fn) in self.layerFields():
                layer = lyr
                field = fn
                break

        if isinstance(field, QgsField):
            field = field.name()

        if not isinstance(layer, QgsVectorLayer) or field not in layer.fields().names():
            return False
        if not TemporalProfileUtils.isProfileField(layer.fields()[field]):
            return False

        crs_pt = point.crs()
        crs_lyr = layer.crs()

        if not crs_pt.isValid():
            logger.error(f'crs_pt is not valid {crs_pt.description()}')
        if not crs_lyr.isValid():
            logger.error(f'crs_lyr is not valid {crs_pt.description()}')

        trans = QgsCoordinateTransform(crs_pt, crs_lyr, QgsProject.instance())
        if not trans.isValid():
            logger.error(f'Unable to get valid QgsCoordinateTransform: {trans}')
            return False

        point = point.toCrs(layer.crs())
        if not isinstance(point, SpatialPoint):
            return False

        # delete previous profile candidates / make them persistent
        k = (layer.id(), field)
        if not layer.isEditable():
            layer.startEditing()

        replace = True
        if replace:
            old_fids = self.mProfileCandidates.get(k, [])
            if len(old_fids) > 0:
                with doEdit(layer):
                    layer.deleteFeatures(old_fids)

        g = QgsGeometry.fromPointXY(point)
        attribute_map = dict()
        f = QgsVectorLayerUtils.createFeature(layer, geometry=g, attributes=attribute_map)

        # todo: settings? Edit graceful
        added_features = None
        with doEdit(layer):
            added_fids = addFeatures(layer, [f])
            added_features = list(layer.getFeatures(added_fids))

        if added_features:
            points = [QgsPointXY(f.geometry().asQPointF()) for f in added_features]
            fids = [f.id() for f in added_features]

            self.mProfileCandidates[k] = fids

            # create a new feature in the target layer
            taskInfo = {'fids': fids,
                        'lid': layer.id(),
                        'field': field,
                        }
            task = LoadTemporalProfileTask(ts.sourceUris(),
                                           points=points,
                                           crs=layer.crs(),
                                           n_threads=min(6, os.cpu_count(), ),
                                           info=taskInfo,
                                           description='Load temporal profiles',
                                           )
            task.executed.connect(self.onTemporalProfileLoaded)
            task.taskCompleted.connect(self.onTaskFinished)
            task.taskTerminated.connect(self.onTaskFinished)
            task.progressChanged.connect(self.loadingProgress)
            task.interimResults.connect(self.onInterimResults)

            # cancel older tasks if still running
            for t in self.mTasks:
                t.cancel()

            self.mTasks.append(task)
            if run_async:
                tm: QgsTaskManager = QgsApplication.instance().taskManager()
                # tid = tm.addTask(task)
                tm.addTask(task)
            else:
                task.finished(task.run_serial())
        self.candidatesChanged.emit()
        return True

    def onLayerFeatureSelectionChanged(self, *args, **kwds):

        selected_features = {}
        for layer in self.mModel.layers():
            fids = layer.selectedFeatureIds()
            if len(fids) > 0:
                selected_features[layer.id()] = fids
        self.featureSelectionChanged.emit(selected_features)

    def onSelectFeatures(self, select_features: Dict[str, List[int]]):

        for lid, fids in select_features.items():
            layer = self.project().mapLayer(lid)
            if isinstance(layer, QgsVectorLayer) and layer.isValid():
                layer.selectByIds(fids)

    def onInterimResults(self, *args):

        # s = ""
        pass

    def onTaskFinished(self):
        task = self.sender()

        if task in self.mTasks:
            self.mTasks.remove(task)

        self.loadingProgress.emit(0)

    def onTemporalProfileLoaded(self, success, results):
        task = self.sender()

        if not isinstance(task, LoadTemporalProfileTask):
            return

        if success:
            try:
                # where should we add the profiles to?
                taskInfo = task.info()
                lid = taskInfo.get('lid')
                field = taskInfo.get('field')
                fids = taskInfo.get('fids')

                any_change = False
                lyr = self.project().mapLayer(lid)
                if isinstance(lyr, QgsVectorLayer):
                    with doEdit(lyr):
                        i_field = lyr.fields().lookupField(field)
                        if i_field >= 0:
                            all_fids = lyr.allFeatureIds()
                            for fid, profile in zip(fids, task.profiles()):
                                if fid in all_fids:
                                    changed = lyr.changeAttributeValue(fid, i_field, profile)
                                    if not changed:
                                        print(lyr.error())
                                        break
                                    else:
                                        any_change = True
                if any_change:
                    self.updatePlot()

                logger.debug(f'Loaded temporal profile: {task.info()}')
            except Exception as ex:
                logger.warning(f'Failed to load temporal profile: {ex}\n{task.info()}')

        # s = ""

    def setFilter(self, filter: str):
        self.mProxyModel.setFilterWildcard(filter)

    def treeView(self) -> PlotSettingsTreeView:
        self.mTreeView

    def initVisualization(self, vis: TPVisGroup):
        """
        Initializes a TPVisGroup visualization by connecting it to the TimeSeries etc.
        """
        vis.setProject(self.project())
        ts = self.timeSeries()
        if isinstance(ts, TimeSeries):
            vis.setTimeSeries(ts)

        vis.addSensors(self.timeSeries().sensors())

        # is_initialized = TemporalProfileUtils.isProfileLayer(vis.layer())
        # initialize from the existing visualization
        for v in reversed(self.mModel.visualizations()):
            lyr = v.layer()
            field = v.field()

            if TemporalProfileUtils.isProfileLayer(lyr) and field in lyr.fields().names() and (
                TemporalProfileUtils.isProfileField(lyr.fields()[field])
            ):
                vis.setLayer(lyr)
                vis.setField(field)
                # other settings to copy?
                return

        # initialize with a temporal profile layer not shown yet
        for lyr in self.mModel.project().mapLayers().values():
            if TemporalProfileUtils.isProfileLayer(lyr):
                field = TemporalProfileUtils.profileFields(lyr).field(0)
                if lyr.id() not in self.project().mapLayers():
                    raise ValueError('Layer is missing from the project')
                # vis.setProject(lyr.project())
                vis.setLayer(lyr)
                vis.setField(field)
                return

    def cancelLoadingTask(self):
        for task in self.mTasks[:]:
            task.cancel()

    def createVisualization(self, *args) -> TPVisGroup:
        """
        Create and initialize a new temporal profile visualization (TPVisGroup)
        """
        v = TPVisGroup()
        self.initVisualization(v)
        self.mModel.addVisualizations(v)
        return v

    def selectLayer(self, layer: QgsVectorLayer) -> bool:
        """
        Selects the 1st. TPVisGroup visualization that corresponds to the given layer.
        """
        if isinstance(layer, QgsVectorLayer):
            lid = layer.id()
            m = self.mTreeView.model()
            for r in range(m.rowCount()):
                idx = m.index(r, 0)
                item = m.data(idx, Qt.ItemDataRole.UserRole)
                if isinstance(item, TPVisGroup) and item.mLayerID == lid:
                    sm: QItemSelectionModel = self.mTreeView.selectionModel()
                    sm.select(idx,
                              QItemSelectionModel.SelectionFlag.SelectCurrent | QItemSelectionModel.SelectionFlag.Rows)
                    return True
        return False

    def selectedFeatures(self) -> List[Tuple[QgsVectorLayer, List[int]]]:

        results = []
        for vis in self.selectedVisualizations():
            lyr = vis.layer()
            if isinstance(lyr, QgsVectorLayer) and lyr.isValid():
                sids = lyr.selectedFeatureIds()
                if len(sids) > 0:
                    results.append((lyr, sids))
        return results

    def selectedVisualizations(self) -> List[TPVisGroup]:
        """
        Returns the currently selected visualizations
        :return: list
        """
        indices = self.mTreeView.selectedIndexes()
        selected = []
        for idx in indices:
            item = idx.data(Qt.ItemDataRole.UserRole)
            if isinstance(item, TPVisGroup) and item not in selected:
                selected.append(item)
        return selected

    def removeSelectedVisualizations(self):

        to_remove = self.selectedVisualizations()
        if len(to_remove) > 0:
            self.mModel.removeVisualizations(to_remove)

    def func_select_profile(self, pdi):

        if isinstance(pdi, DateTimePlotDataItem):
            p = QPen(pdi.mDefaultStyle.linePen)
            # p.setColor(QColor('yellow'))
            p.setWidth(p.width() + 3)
            pdi.setPen(p)

    def settings(self) -> dict:
        return self.mModel.settingsMap()

    def updatePlotIfChanged(self):

        settings = self.settings()
        if settings != self.mLastSettings:

            update_heavy = False
            # update_stats = False

            g_new = settings.get('general', {})
            g_old = self.mLastSettings.get('general', {})
            if g_new != g_old:
                requires_replot = ['antialias']
                for k in requires_replot:
                    if g_new.get(k) != g_old.get(k):
                        update_heavy = True
                        break

            if update_heavy:
                self.updatePlot(settings)

    def updatePlot(self, settings: dict = None):

        if settings is None:
            settings = self.settings()

        # print('# Update plot')

        errors = dict()

        def settingsValue(key: Union[str, List[str]], default=None):
            if isinstance(key, str):
                key = key.split('/')
            if not isinstance(key, list):
                raise TypeError(f'Expected key to be list, got {type(key).__name__}')
            item = settings
            for k in key:
                if isinstance(item, dict) and k in item:
                    item = item[k]
                else:
                    return default
            return item

        # pw = self.mPlotWidget
        #
        # cand_target_layer, cand_target_field = settings.get('candidates', {}).get('candidate_target', (None, None))
        cand_linestyle = settingsValue('general/candidates/line_style')
        if cand_linestyle is None:
            cand_linestyle = PlotStyle()
            cand_linestyle.setLineColor(QColor('green'))
            cand_linestyle.setLineWidth(3)
        elif isinstance(cand_linestyle, dict):
            cand_linestyle = PlotStyle.fromMap(cand_linestyle)

        if not isinstance(cand_linestyle, PlotStyle):
            raise TypeError(f'Expected cand_linestyle to be PlotStyle, got {type(cand_linestyle).__name__}')

        antialias = settingsValue('general/antialias', False)

        new_plotitems = []
        project = self.project()
        PROFILE_CANDIDATES = self.profileCandidates()

        SENSOR_SPECS: Dict[str, Dict] = dict()
        SID2MATCH = dict()
        sensor_settings = [view['sensors'] for view in settings['visualizations']]
        layers = []
        for i, vis in enumerate(settings['visualizations']):
            vis: dict
            if not vis.get('show', False):
                continue

            vis_layer = vis['layer']
            if not isinstance(vis_layer, dict):
                continue
            lyr = project.mapLayer(vis_layer['id'])
            if not isinstance(lyr, QgsVectorLayer):
                lyr = QgsVectorLayer(vis_layer['name'])

            if not isinstance(lyr, QgsVectorLayer):
                continue

            vis_field = vis['field']
            if vis_field not in lyr.fields().names():
                continue

            VIS_PROFILE_CANDIDATES: List[int] = PROFILE_CANDIDATES.get((lyr.id(), vis_field), [])
            layers.append(lyr)

            # prepare/compile sensor expressions
            # compiles the expressions that are used to calculate the x and y values

            request = QgsFeatureRequest()

            context = QgsExpressionContext()
            context.appendScope(QgsExpressionContextUtils.globalScope())
            context.appendScope(QgsExpressionContextUtils.projectScope(project))
            context.appendScope(QgsExpressionContextUtils.layerScope(lyr))
            request.setExpressionContext(context)

            if len(VIS_PROFILE_CANDIDATES) > 0:
                requestCandidates = QgsFeatureRequest()
                requestCandidates.setExpressionContext(QgsExpressionContext(context))
                requestCandidates.setFilterFids(VIS_PROFILE_CANDIDATES)
                candidateFeatures = lyr.getFeatures(requestCandidates)
            else:
                candidateFeatures = []

            filter_expression = vis.get('filter')
            if filter_expression and filter_expression != '':
                # print(f'# SET FEATURE FILTER {filter_expression}')
                request.setFilterExpression(filter_expression)

            layer_line_style: PlotStyle = PlotStyle.fromMap(vis['line_style'])

            # LUT_SENSOR = {s['sensor_id']: s for s in vis['sensors']}
            selected_fids: List[int] = lyr.selectedFeatureIds()
            if self.showSelectedOnly():
                request.setFilterFids(selected_fids)

            BAND_EXPRESSIONS = dict()
            SENSOR_VISUALS = dict()
            LABEL_EXPRESSION = QgsExpression(vis.get('label', lyr.displayExpression()))
            # s = ""

            fid_done = set()
            for feature in chain(candidateFeatures, lyr.getFeatures(request)):
                feature: QgsFeature
                is_candidate: bool = feature.id() in VIS_PROFILE_CANDIDATES
                if feature.id() in fid_done:
                    continue
                else:
                    fid_done.add(feature.id())

                feature_context = QgsExpressionContext(context)
                feature_context.setFeature(feature)

                attributeMap: dict = feature.attributeMap()
                tpData = TemporalProfileUtils.profileDict(attributeMap.get(vis_field))
                if not isinstance(tpData, dict):
                    continue

                # missing_sensor_settings = []
                # collect for each sensor some specifications that we use to calculate the x and y values
                # added_sensor_settings: bool = False

                for i_sid, sid in enumerate(tpData[TemporalProfileUtils.SensorIDs]):

                    # get the SENSOR_SPECS to be used for the given sid
                    # if undefined for a profile sid, create one
                    if sid not in SENSOR_SPECS:
                        # check if the same sensor is already known,
                        # e.g., with different name from the sensor panels
                        match = self.timeSeries().findMatchingSensor(sid)
                        if isinstance(match, SensorInstrument):
                            # check if the same sensor is already known,
                            # e.g., with different name from the sensor panels
                            if match.id() not in SENSOR_SPECS:
                                SENSOR_SPECS[match.id()] = TemporalProfileUtils.sensorSpecs(match.id())
                            # use specifications of matching sensor for the linked sid too
                            SENSOR_SPECS[sid] = SENSOR_SPECS[match.id()]
                            SID2MATCH[sid] = match.id()
                        else:
                            # the sensor does not exist in the time series and has no matching sensor
                            # add it to the list of all available sensors
                            sensor = SensorInstrument(sid)
                            # added = self.timeSeries().addSensors(sensor)
                            self.timeSeries().addSensors(sensor)
                            SENSOR_SPECS[sid] = TemporalProfileUtils.sensorSpecs(sid)
                            SENSOR_SPECS[sensor.id()] = SENSOR_SPECS[sid]
                            SID2MATCH[sid] = sensor.id()
                            # Adding a sensor creates settings for subsequent views too.
                            sensor_settings = [view['sensors'] for view in self.settings()['visualizations']]

                    # Each view prepares its own expressions, even for sensors shared with other views.
                    if sid not in BAND_EXPRESSIONS:
                        match_id = SID2MATCH.get(sid, sid)
                        if match_id not in BAND_EXPRESSIONS:
                            SID2VIS = {v['sensor_id']: v for v in sensor_settings[i]}
                            vis_sensor = SID2VIS[match_id]
                            prepared_expr = None
                            if vis_sensor['show']:
                                prepared_expr, error = TemporalProfileUtils.prepareBandExpression(
                                    vis_sensor['expression'])
                            BAND_EXPRESSIONS[match_id] = prepared_expr
                            SENSOR_VISUALS[match_id] = vis_sensor

                        BAND_EXPRESSIONS[sid] = BAND_EXPRESSIONS[match_id]
                        SENSOR_VISUALS[sid] = SENSOR_VISUALS[match_id]

                # get the x and y values to show
                try:
                    results = TemporalProfileUtils.applyExpressions(tpData, feature, BAND_EXPRESSIONS, SENSOR_SPECS)
                except Exception as ex:
                    print(ex, file=sys.stderr)
                    break
                for e in results.get('errors', []):
                    errors[e] = errors.get(e, 0) + 1
                n = results['n']
                all_x = results['x']
                all_y = results['y']

                all_symbols = np.empty(n, dtype=object)
                all_symbol_pens = np.empty(n, dtype=object)
                all_symbol_brushes = np.empty(n, dtype=object)
                all_symbol_sizes = np.empty(n, dtype=int)

                # set the sensor-specific style for the data values
                for sid, is_sensor in results['sensor_indices'].items():
                    vis_sensor = SENSOR_VISUALS[sid]
                    if vis_sensor['show'] or is_candidate:

                        symbol_style: PlotStyle = PlotStyle.fromMap(vis_sensor['symbol_style'])
                        if is_candidate:
                            symbol_style.setMarkerLinecolor(cand_linestyle.linePen.color())

                        all_symbols[is_sensor] = symbol_style.markerSymbol
                        all_symbol_pens[is_sensor] = mkPen(symbol_style.markerPen)
                        all_symbol_brushes[is_sensor] = mkBrush(symbol_style.markerBrush)
                        all_symbol_sizes[is_sensor] = symbol_style.markerSize
                    # else:
                    #     s = ""

                # data = {'x': timestamps,
                #        'y': all_y.astype(float)}
                if np.any(np.isfinite(all_y)):
                    feature_line_style = layer_line_style.clone()
                    if is_candidate:
                        # style profile candidate
                        feature_line_style.setLinePen(cand_linestyle.linePen)

                    name = None

                    if LABEL_EXPRESSION.isValid():
                        expr = QgsExpression(LABEL_EXPRESSION)
                        result = expr.evaluate(feature_context)
                        if expr.hasParserError():
                            # s = ""
                            pass
                        elif expr.hasEvalError():
                            # s = ""
                            pass
                        else:
                            if result is None:
                                name = None
                            else:
                                name = f'{result}'
                    if name is None:
                        name = f'Feature {feature.id()}'
                    pdi = DateTimePlotDataItem(all_x, all_y,
                                               pen=feature_line_style.linePen,
                                               name=name,
                                               symbol=all_symbols.tolist(),
                                               symbolSize=all_symbol_sizes.tolist(),
                                               symbolPen=all_symbol_pens.tolist(),
                                               symbolBrush=all_symbol_brushes.tolist(),
                                               hoverable=True,
                                               pxMode=True,
                                               antialias=antialias,
                                               )

                    pdi.setSelectedStyle(self.func_select_profile)
                    pdi.setSelected(feature.id() in selected_fids)
                    # print(f'#PDI={pdi}')
                    pdi.setTemporalProfile(tpData, results['indices'])

                    pdi.scatter.opts['hoverable'] = True
                    pdi.scatter.setData(hoverSize=all_symbol_sizes[0] + 2,
                                        hoverPen=mkPen('yellow'))
                    # pdi.scatter.opts['hoverSymbol'] = all_symbols
                    # pdi.scatter.opts['hoverSymbolSize'] = all_symbol_sizes + 2
                    # pdi.scatter.opts['hoverPen'] = QPen(QColor('yellow'))

                    pdi.scatter.opts['tip'] = None  # self.onTip
                    # pdi.scatter.setAcceptHoverEvents(True)
                    # pdi.curve.setToolTip('Foobar')
                    # pdi.setAcceptHoverEvents(True)
                    # Create a new plot item that uses one line
                    # color but different symbols for each sensor
                    # pdi.setAcceptHoverEvents(True)
                    # pdi.setAcceptHoverEvents(True)
                    # pdi.curve.setAcceptHoverEvents(True)
                    # pdi.setAcceptTouchEvents(True)
                    pdi.mLayerId = lyr.id()
                    pdi.mVisualizationIndex = i
                    pdi.mFeatureID = feature.id()
                    if is_candidate:
                        pdi.setZValue(999998)
                    # pdi.sigPointsClicked.connect(self.mPlotWidget.onPointsClicked)
                    # pdi.sigPointsHovered.connect(self.mPlotWidget.onPointsHovered)
                    # pdi.sigClicked.connect(self.mPlotWidget.onCurveClicked)
                    new_plotitems.append(pdi)

        self.mPlotWidget.plotItem.clearPlots()
        # self.mPlotWidget.mLegendItem1.clear()
        for item in new_plotitems:
            # item.scatter.sigHovered.connect(self.mPlotWidget.onPointsHovered)
            # item.scatter.sigClicked.connect(self.mPlotWidget.onPointsClicked)
            # item.sigClicked.connect(self.itemClicked)
            # item.sigPointsHovered.connect(self.pointsHovered)
            self.mPlotWidget.plotItem.addItem(item)
            # self.mPlotWidget.mLegendItem1.addLegend(item)

        if len(errors) > 0:
            info = ['TemporalProfile plotting errors:']
            for e, cnt in errors.items():
                info.append(f'{cnt}x: {e}')
            print('\n'.join(info), file=sys.stderr)

    def onTip(self, *args, **kwds) -> str:
        return ''

    def initPlot(self):

        # create a visualization for each known temporal profile layer
        project = self.project()
        if not isinstance(project, QgsProject):
            raise TypeError(f'Expected project to be QgsProject, got {type(project).__name__}')

        for lyr in TemporalProfileUtils.profileLayers(project):
            fields: QgsFields = TemporalProfileUtils.profileFields(lyr)
            exampleData = exampleField = None
            for feature in lyr.getFeatures():
                for exampleField in fields:
                    dump = TemporalProfileUtils.profileDict(feature[exampleField.name()])
                    if dump:
                        exampleData = dump
                        break
                if exampleData:
                    break
            vis = TPVisGroup()
            vis.setProject(self.project())
            self.initVisualization(vis)
            self.mModel.addVisualizations(vis)

        if len(self.mModel.visualizations()) > 0:
            # try:
            #     project.layersAdded.disconnect(self.initPlot)
            # # except Exception as ex:
            # except Exception:
            #     pass

            self.updatePlot()

    def setTimeSeries(self, timeseries: TimeSeries):
        self.mModel.setTimeSeries(timeseries)

    def timeSeries(self) -> TimeSeries:
        return self.mModel.timeSeries()

    def project(self) -> QgsProject:
        return self.mModel.project()

    def setProject(self, project: QgsProject):
        self.mModel.setProject(project)

        self.mTreeView.setProject(project)

        if not self.mIsInitialized:
            self.initPlot()


class TemporalProfileDock(QgsDockWidget):
    sigMoveToDate = pyqtSignal(QDateTime, str)
    layerAttributeTableRequest = pyqtSignal(list)

    def __init__(self, *args, **kwds):
        super().__init__(*args, **kwds)

        ui_path = DIR_UI / f'{self.__class__.__name__.lower()}.ui'
        loadUi(ui_path, self)

        self.mPlotWidget: DateTimePlotWidget
        self.mTreeView.layerAttributeTableRequest.connect(self.layerAttributeTableRequest)
        self.mVectorLayerTool: Optional[VectorLayerTools] = None

        self.mVis = TemporalProfileVisualization(self.mTreeView, self.mPlotWidget)
        self.mVis.candidatesChanged.connect(self.updateActions)
        self.mVis.mModel.updateLayerRequest.connect(self.updateActions)
        self.mTreeView.selectionModel().selectionChanged.connect(self.updateActions)

        self.mVis.loadingProgress.connect(self.setProgress)
        self.mVis.moveToDate.connect(self.sigMoveToDate)
        self.mVis.featureSelectionChanged.connect(self.onFeatureSelectionChanged)
        self.mLineEdit: QgsFilterLineEdit
        self.mLineEdit.valueChanged.connect(self.mVis.setFilter)

        self.actionRefreshPlot.triggered.connect(lambda: self.mVis.updatePlot())
        self.actionAddVisualization.triggered.connect(self.mVis.createVisualization)
        self.actionRemoveVisualization.triggered.connect(self.mVis.removeSelectedVisualizations)
        self.actionAcceptCandidate.triggered.connect(self.mVis.acceptCandidates)
        self.actionDeselect.triggered.connect(self.deselect)
        self.actionSaveTemporalProfiles.triggered.connect(self.saveTemporalProfiles)
        self.actionPanToSelected.triggered.connect(self.panToSelected)
        self.actionZoomToSelected.triggered.connect(self.zoomToSelected)
        self.actionShowAttributeTable.setEnabled(False)
        self.actionShowAttributeTable.triggered.connect(
            lambda: self.layerAttributeTableRequest.emit(self.mTreeView.selectedLayers()))
        self.onFeatureSelectionChanged(dict())
        self.actionShowSelectedProfileOnly.toggled.connect(self.mVis.setShowSelectedOnly)

        self.btnCancelTask.clicked.connect(self.mVis.cancelLoadingTask)
        self.progressWidget.setVisible(False)

        self.updateActions()

    def saveTemporalProfiles(self):
        selected = self.mTreeView.selectedProfileVisualizations()
        sources = []
        for index, view in enumerate(self.mVis.mModel.visualizations()):
            layer = view.layer()
            if isinstance(layer, QgsVectorLayer) and layer.isValid():
                items = [item for item in self.mPlotWidget.plotItem.dateTimePlotDataItems()
                         if item.mVisualizationIndex == index and item.mLayerId == layer.id() and item.isVisible()]
                if not selected or view in selected or any(item.isSelected() for item in items):
                    sources.append((f'{index + 1}. {layer.name()} ({view.field()})', layer, items))
        if sources:
            dialog = SaveTemporalProfilesDialog(sources, self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.open()

    def updateActions(self):

        self.actionAcceptCandidate.setEnabled(self.mVis.hasCandidates())
        selectedLayers = self.mTreeView.selectedLayers()

        has_selected_layers = len(selectedLayers) > 0
        self.actionShowAttributeTable.setEnabled(has_selected_layers)
        self.actionSaveTemporalProfiles.setEnabled(bool(self.mVis.mModel.layers()))
        b = False
        for lyr in selectedLayers:
            lyr: QgsVectorLayer
            if lyr.selectedFeatureCount() > 0:
                b = True
                break
        self.actionPanToSelected.setEnabled(b)
        self.actionZoomToSelected.setEnabled(b)
        self.actionDeselect.setEnabled(b)

    def onFeatureSelectionChanged(self, selected_features: dict):
        has_selected = len(selected_features) > 0
        self.actionPanToSelected.setEnabled(has_selected)
        self.actionZoomToSelected.setEnabled(has_selected)
        self.actionDeselect.setEnabled(has_selected)

    def deselect(self):
        for lyr, fids in self.mVis.selectedFeatures():
            new_selection = [fid for fid in lyr.selectedFeatureIds() if fid not in fids]
            lyr.selectByIds(new_selection)

    def panToSelected(self):
        if isinstance(self.mVectorLayerTool, VectorLayerTools):
            for lyr, fids in self.mVis.selectedFeatures():
                self.mVectorLayerTool.panToFeatures(lyr, fids)

    def zoomToSelected(self):
        if isinstance(self.mVectorLayerTool, VectorLayerTools):

            for lyr, fids in self.mVis.selectedFeatures():
                self.mVectorLayerTool.zoomToFeatures(lyr, fids)

    def setProgress(self, progress: float):
        btnCancelTask: QToolButton = self.btnCancelTask
        pBar: QProgressBar = self.mProgressBar
        progress = int(progress)
        canCancel = 0 < progress < 100
        pBar.setValue(int(progress))
        btnCancelTask.setEnabled(canCancel)
        if progress == 100:
            pBar.setValue(0)

    def filterLineEdit(self) -> QgsFilterLineEdit:
        return self.mLineEdit

    def setProject(self, project: QgsProject):
        self.mVis.setProject(project)

    def project(self) -> QgsProject:
        return self.mVis.project()

    def setTimeSeries(self, timeseries: TimeSeries):
        self.mVis.setTimeSeries(timeseries)

    def setMapDateRange(self, d0: Optional[QDateTime], d1: Optional[QDateTime]):
        if isinstance(d0, QDateTime) and isinstance(d1, QDateTime):
            self.mVis.mPlotWidget.setMapDateRange(d0, d1)

    def setVectorLayerTools(self, vectorLayerTools: VectorLayerTools):
        self.mVectorLayerTool = vectorLayerTools

    def loadTemporalProfile(self, *args, **kwds):
        self.mVis.loadTemporalProfile(*args, **kwds)
