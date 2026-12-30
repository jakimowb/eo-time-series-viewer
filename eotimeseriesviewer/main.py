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
import json
import logging
import os
import re
import sys
import webbrowser
from pathlib import Path
from typing import Dict, List, Match, Optional, Pattern, Tuple, Union

import qgis.utils
from qgis.PyQt.QtCore import QMetaType
from qgis.PyQt.QtCore import pyqtSignal, pyqtSlot, QDateTime, QFile, QObject, QRect, QSize, Qt
from qgis.PyQt.QtGui import QCloseEvent, QIcon
from qgis.PyQt.QtWidgets import QAction, QApplication, QComboBox, QDialog, QDialogButtonBox, QDockWidget, QFileDialog, \
    QHBoxLayout, QLabel, QMainWindow, QMenu, QProgressBar, QProgressDialog, QSizePolicy, QToolBar, QToolButton, QWidget
from qgis.PyQt.QtWidgets import QMessageBox
from qgis.PyQt.QtXml import QDomCDATASection, QDomDocument, QDomElement
from qgis.core import edit, Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, \
    QgsExpressionContext, QgsFeature, QgsField, QgsFields, QgsFillSymbol, QgsGeometry, QgsMapLayer, QgsMessageOutput, \
    QgsPointXY, QgsProcessingContext, QgsProcessingFeedback, QgsProcessingMultiStepFeedback, QgsProcessingRegistry, \
    QgsProcessingUtils, QgsProject, QgsProjectArchive, QgsProviderRegistry, QgsProviderSublayerDetails, \
    QgsRasterLayer, QgsSingleSymbolRenderer, QgsTask, QgsTaskManager, QgsVectorLayer, QgsWkbTypes, QgsZipUtils
from qgis.gui import QgisInterface, QgsDockWidget, QgsFileWidget, QgsLayerTreeView, QgsMapCanvas, \
    QgsMapLayerConfigWidgetFactory, QgsMessageBar, QgsMessageViewer, QgsStatusBar, QgsTaskManagerWidget

import eotimeseriesviewer
import eotimeseriesviewer.labeling
from eotimeseriesviewer import DIR_UI, DOCUMENTATION, LOG_MESSAGE_TAG
from eotimeseriesviewer.about import AboutDialogUI
from eotimeseriesviewer.dateparser import DateTimePrecision
from eotimeseriesviewer.docks import LabelDockWidget, SpectralLibraryDockWidget
from eotimeseriesviewer.forceinputs import FindFORCEProductsTask, FORCEProductImportDialog
from eotimeseriesviewer.layerstyling import LayerStylingPanel
from eotimeseriesviewer.mapcanvas import MapCanvas
from eotimeseriesviewer.mapvisualization import MapView, MapViewDock, MapWidget
from eotimeseriesviewer.processing.processingalgorithms import (CreateEmptyTemporalProfileLayer,
                                                                EOTSVProcessingProvider, ReadTemporalProfiles)
from eotimeseriesviewer.qgispluginsupport.qps.cursorlocationvalue import CursorLocationInfoDock
from eotimeseriesviewer.qgispluginsupport.qps.layerproperties import (showLayerPropertiesDialog,
                                                                      pasteStyleFromClipboard, pasteStyleToClipboard)
from eotimeseriesviewer.qgispluginsupport.qps.maptools import MapTools
from eotimeseriesviewer.qgispluginsupport.qps.reimplementation.algorithmwidget import AlgorithmWidget
from eotimeseriesviewer.qgispluginsupport.qps.speclib.core import create_profile_field, profile_field_list, \
    is_spectral_library
from eotimeseriesviewer.qgispluginsupport.qps.speclib.core.spectrallibrary import SpectralLibraryUtils
from eotimeseriesviewer.qgispluginsupport.qps.speclib.core.spectralprofile import encodeProfileValueDict
from eotimeseriesviewer.qgispluginsupport.qps.speclib.gui.spectrallibrarywidget import SpectralLibraryWidget
from eotimeseriesviewer.qgispluginsupport.qps.speclib.gui.spectralprofilesources import StandardLayerProfileSource
from eotimeseriesviewer.qgispluginsupport.qps.subdatasets import subLayers
from eotimeseriesviewer.qgispluginsupport.qps.utils import file_search, loadUi, SpatialExtent, SpatialPoint
from eotimeseriesviewer.sensors import has_sensor_id, SensorInstrument, SensorMockupDataProvider
from eotimeseriesviewer.settings.settings import EOTSVSettingsManager
from eotimeseriesviewer.settings.widget import EOTSVSettingsWidgetFactory
from eotimeseriesviewer.tasks import EOTSVTask
from eotimeseriesviewer.temporalprofile.temporalprofile import TemporalProfileUtils
from eotimeseriesviewer.temporalprofile.visualization import TemporalProfileDock
from eotimeseriesviewer.timeseries.timeseries import TimeSeries, \
    TimeSeriesDate, TimeSeriesSource
from eotimeseriesviewer.timeseries.widgets import TimeSeriesDock, TimeSeriesTreeView, TimeSeriesWidget
from eotimeseriesviewer.utils import fixMenuButtons
from eotimeseriesviewer.vectorlayertools import EOTSVVectorLayerTools

logger = logging.getLogger(__name__)

DEBUG = False

SPECTRA_PROFILE_FIELDS = QgsFields()
SPECTRA_PROFILE_FIELDS.append(create_profile_field('profiles'))
SPECTRA_PROFILE_FIELDS.append(QgsField('date', QMetaType.Type.QDate))
SPECTRA_PROFILE_FIELDS.append(QgsField('doy', QMetaType.Type.Int))
SPECTRA_PROFILE_FIELDS.append(QgsField('sensor', QMetaType.Type.QString))


class EOTimeSeriesViewerUI(QMainWindow):
    sigAboutToBeClosed = pyqtSignal()

    def __init__(self, parent=None):
        """Constructor."""
        super(EOTimeSeriesViewerUI, self).__init__(parent)
        loadUi(DIR_UI / 'timeseriesviewer.ui', self)

        self.setCentralWidget(self.mMapWidget)

        self.addActions(self.findChildren(QAction))
        from eotimeseriesviewer import TITLE, icon, __version__

        self.mInitResized = False
        self.mMapToolActions = []
        self.setWindowTitle('{} ({})'.format(TITLE, __version__))
        self.setWindowIcon(icon())
        if sys.platform == 'darwin':
            self.menuBar().setNativeMenuBar(False)

        # set button default actions -> this will show the action icons as well
        # I don't know why this is not possible in the QDesigner when QToolButtons are
        # placed outside a toolbar

        area = Qt.DockWidgetArea.LeftDockWidgetArea

        # self.dockRendering = addDockWidget(docks.RenderingDockUI(self))

        from eotimeseriesviewer.mapvisualization import MapViewDock
        self.dockMapViews: MapViewDock = self.addDockWidget(area, MapViewDock(self))
        # self.dockProcessingToolbox = self.addDockWidget(area, processing.gui.ProcessingToolbox.ProcessingToolbox())
        # self.tabifyDockWidget(self.dockMapViews, self.dockProcessingToolbox)
        self.dockMapViews.raise_()

        # self.tabifyDockWidget(self.dockMapViews, self.dockRendering)
        # self.tabifyDockWidget(self.dockSensors, self.dockCursorLocation)

        area = Qt.DockWidgetArea.BottomDockWidgetArea
        # from timeseriesviewer.mapvisualization import MapViewDockUI
        # self.dockMapViews = addDockWidget(MapViewDockUI(self))

        self.dockTimeSeries: TimeSeriesDock = self.addDockWidget(area, TimeSeriesDock(self))

        tbar: QToolBar = self.dockTimeSeries.timeSeriesWidget().toolBar()
        tbar.addSeparator()
        tbar.addAction(self.actionAddTSD)
        tbar.addAction(self.actionRemoveTSD)
        tbar.addAction(self.actionLoadTS)
        tbar.addAction(self.actionSaveTS)
        tbar.addSeparator()
        tbar.addAction(self.actionClearTS)
        self.dockTimeSeries.timeSeriesWidget().sigTimeSeriesDatesSelected.connect(self.actionRemoveTSD.setEnabled)

        self.dockProfiles = self.addDockWidget(area, TemporalProfileDock(self))

        area = Qt.DockWidgetArea.BottomDockWidgetArea
        # panel = SpectralLibraryPanel(self)

        # self.dockSpectralLibrary = self.addDockWidget(area, panel)

        # self.tabifyDockWidget(self.dockTimeSeries, self.dockSpectralLibrary)
        # self.tabifyDockWidget(self.dockTimeSeries, self.dockProfiles)
        # self.tabifyDockWidget(self.dockTimeSeries, self.dockLabeling)

        area = Qt.DockWidgetArea.RightDockWidgetArea

        self.dockTaskManager = QgsDockWidget('Task Manager')
        self.dockTaskManager.setWidget(QgsTaskManagerWidget(QgsApplication.taskManager()))
        self.dockTaskManager.setAllowedAreas(
            Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.dockTaskManager = self.addDockWidget(area, self.dockTaskManager)

        from eotimeseriesviewer.systeminfo import SystemInfoDock
        from eotimeseriesviewer.sensorvisualization import SensorDockUI

        self.dockSystemInfo = self.addDockWidget(area, SystemInfoDock(self))
        self.dockSystemInfo.setVisible(False)

        self.dockSensors = self.addDockWidget(area, SensorDockUI(self))
        self.dockLayerStyling = self.addDockWidget(area, LayerStylingPanel(self))
        self.dockCursorLocation = self.addDockWidget(area, CursorLocationInfoDock(self))

        self.tabifyDockWidget(self.dockSensors, self.dockLayerStyling)
        self.tabifyDockWidget(self.dockSensors, self.dockCursorLocation)
        self.tabifyDockWidget(self.dockSensors, self.dockSystemInfo)
        self.tabifyDockWidget(self.dockSensors, self.dockTaskManager)
        self.dockSensors.raise_()

        for dock in self.findChildren(QDockWidget):
            self.menuPanels.addAction(dock.toggleViewAction())

        self.dockTimeSeries.raise_()

    def addDockWidget(self, area: Qt.DockWidgetArea, dock: QDockWidget, **kwargs) -> QDockWidget:
        """
        shortcut to add a created dock and return it
        :param area:
        :param dock:
        :return:
        """
        dock.setParent(self)
        super().addDockWidget(area, dock)
        return dock

    def registerMapToolAction(self, a: QAction) -> QAction:
        """
        Registers this action as map tools action. If triggered, all other mapt tool actions with be set unchecked
        :param a: QAction
        :return: QAction
        """

        if not isinstance(a, QAction):
            raise TypeError(f'Expected a to be QAction, got {type(a).__name__}')
        if a not in self.mMapToolActions:
            self.mMapToolActions.append(a)
        a.setCheckable(True)
        a.toggled.connect(lambda b, action=a: self.onMapToolActionToggled(b, action))
        return a

    def onMapToolActionToggled(self, b: bool, action: QAction):
        """
        Reacts on toggling a map tool
        :param b:
        :param action:
        """
        if not isinstance(action, QAction):
            raise TypeError(f'Expected action to be QAction, got {type(action).__name__}')
        otherActions = [a for a in self.mMapToolActions if a != action]

        # enable / disable the other maptool actions
        if b is True:
            for a in otherActions:
                if not isinstance(a, QAction):
                    raise TypeError(f'Expected a to be QAction, got {type(a).__name__}')
                a.setChecked(False)

        else:
            otherSelected = [a for a in otherActions if a.isChecked()]
            if len(otherSelected) == 0:
                action.setChecked(True)

        b = self.actionIdentify.isChecked()
        self.optionIdentifyCursorLocation.setEnabled(b)
        self.optionIdentifySpectralProfile.setEnabled(b)
        self.optionIdentifyTemporalProfile.setEnabled(b)
        self.optionMoveCenter.setEnabled(b)

    def closeEvent(self, a0: QCloseEvent):
        self.sigAboutToBeClosed.emit()
        super().closeEvent(a0)

    """
    def resizeEvent(self, event:QResizeEvent):

        super(TimeSeriesViewerUI, self).resizeEvent(event)

        if False and not self.mInitResized:
            pass
        w = 0.5
        minH = int(self.size().height() * w)
        print(minH)
        #self.mCentralWidget.setMinimumHeight(minH)
        for d in self.findChildren(QDockWidget):
            w = d.widget()
            if not isinstance(d, QDockWidget):
                raise TypeError('Expected d to be QDockWidget')
            print((d.objectName(), d.minimumHeight(), d.sizePolicy().verticalPolicy()))
            d.setMinimumHeight(0)
            s = ""
        #self.mCentralWidget.setMinimumWidth(int(self.size().width() * w))
            #self.mInitResized = True
    """


LUT_MESSAGELOGLEVEL = {
    Qgis.MessageLevel.Info: 'INFO',
    Qgis.MessageLevel.Critical: 'INFO',
    Qgis.MessageLevel.Warning: 'WARNING',
    Qgis.MessageLevel.Success: 'SUCCESS',
}


def showMessage(message, title, level):
    v = QgsMessageViewer()
    v.setTitle(title)
    if message.startswith('<html>'):
        v.setMessage(message, QgsMessageOutput.MessageType.MessageHtml)
    else:
        v.setMessage(message, QgsMessageOutput.MessageType.MessageText)
    v.showMessage(True)


class TaskManagerStatusButton(QToolButton):

    def __init__(self, taskManager: QgsTaskManager, parent: QWidget = None):
        super().__init__(parent)

        self.mManager: QgsTaskManager = taskManager
        self.setAutoRaise(True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setLayout(QHBoxLayout())

        self.mInfoLabel = QLabel('', parent=self)
        # self.setStyleSheet('background-color:yellow')
        # self.mInfoLabel.setStyleSheet('background-color:#234521;')
        # self.mInfoLabel.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.mInfoLabel.setWordWrap(False)
        self.mProgressBar = QProgressBar(parent=self)
        self.mProgressBar.setMinimum(0)
        self.mProgressBar.setMaximum(100)
        self.mProgressBar.setMaximumWidth(100)
        self.mProgressBar.setMaximumHeight(18)
        self.layout().setContentsMargins(0, 0, 0, 0)
        self.layout().addWidget(self.mProgressBar)
        self.layout().addWidget(self.mInfoLabel)
        #        self.layout().setStretchFactor(self.mInfoLabel, 2)
        # self.layout().addItem(QSpacerItem(0, 0, QSizePolicy.Expanding, QSizePolicy.Minimum))
        # self.clicked.connect(self.toggleDisplay)
        """
        self.mFloatingWidget = QgsTaskManagerFloatingWidget( manager, parent ? parent->window() : nullptr );
        self.mFloatingWidget.setAnchorWidget( this );
        self.mFloatingWidget.setAnchorPoint( QgsFloatingWidget::BottomMiddle );
        self.mFloatingWidget.setAnchorWidgetPoint( QgsFloatingWidget::TopMiddle );
        self.mFloatingWidget.hide();
        """
        # self.hide()

        self.mManager.taskAdded.connect(self.onTaskAdded)
        # self.mManager.allTasksFinished.connect(self.allFinished)
        # self.mManager.finalTaskProgressChanged.connect(self.overallProgressChanged)
        # self.mManager.countActiveTasksChanged.connect(self.countActiveTasksChanged)

    def onTaskAdded(self, taskID):
        task = self.mManager.task(taskID)

        if isinstance(task, EOTSVTask):
            task.progressChanged.connect(self.updateTaskInfo)
            task.taskCompleted.connect(self.updateTaskInfo)
            task.taskTerminated.connect(self.updateTaskInfo)

    def sizeHint(self):
        m = self.fontMetrics()
        if hasattr(m, 'horizontalAdvance'):
            width = m.horizontalAdvance('X')
        else:
            width = m.width('X')
        width = int(width * 50 * Qgis.UI_SCALE_FACTOR)
        height = super().sizeHint().height() - 5
        return QSize(width, height)

    def activeTasks(self) -> List[QgsTask]:
        results = []
        for t in self.mManager.tasks():
            if isinstance(t, EOTSVTask):
                results.append(t)
                break
        return results

    def updateTaskInfo(self, *args):
        n = 0
        p = 0.0
        activeTasks = self.activeTasks()
        activeTasks = self.activeTasks()
        for t in activeTasks:
            n += 1
            p += t.progress()

        if n == 0:
            p = 0
            self.mInfoLabel.setText('')
        else:
            self.mInfoLabel.setText(activeTasks[-1].description())
            p = int(round(p / n))
        self.mProgressBar.setValue(p)
        self.setVisible(n > 0)


class EOTimeSeriesViewer(QgisInterface, QObject):
    # sigCurrentDateChanged = pyqtSignal(TimeSeriesDate)
    sigCurrentLocationChanged = pyqtSignal([QgsCoordinateReferenceSystem, QgsPointXY],
                                           [QgsCoordinateReferenceSystem, QgsPointXY, QgsMapCanvas])

    sigCurrentSpectralProfilesChanged = pyqtSignal(list)
    sigCurrentTemporalProfilesChanged = pyqtSignal(list)
    currentLayerChanged = pyqtSignal(QgsMapLayer)

    _instance = None

    @staticmethod
    def instance() -> Optional['EOTimeSeriesViewer']:
        """
        Returns the TimeSeriesViewer instance
        :return:
        """
        return EOTimeSeriesViewer._instance

    def __init__(self):
        """
        Constructor of EOTimeSeriesViewer.
        """
        # QObject.__init__(self)
        QgisInterface.__init__(self)
        # QApplication.processEvents()

        if EOTimeSeriesViewer.instance() is not None:
            raise AssertionError('EOTimeSeriesViewer instance already exists.')
        EOTimeSeriesViewer._instance = self
        self.ui = EOTimeSeriesViewerUI()

        # create status bar
        self.ui.statusBar().setStyleSheet("QStatusBar::item {border: none;}")

        # Drop the font size in the status bar by a couple of points
        statusBarFont = self.ui.font()
        fontSize = statusBarFont.pointSize()
        if os.name == 'windows':
            fontSize = max(fontSize - 1, 8)  # bit less on windows, due to poor rendering of small point sizes
        else:
            fontSize = max(fontSize - 2, 6)
        statusBarFont.setPointSize(fontSize)

        self.mStatusBar = QgsStatusBar()
        self.mStatusBar.setParentStatusBar(self.ui.statusBar())
        self.mStatusBar.setFont(statusBarFont)

        self.ui.statusBar().setFont(statusBarFont)
        self.ui.statusBar().addPermanentWidget(self.mStatusBar, 1)

        self.mTaskManager = QgsApplication.taskManager()
        self.mTaskManagerButton = TaskManagerStatusButton(self.mTaskManager, parent=self.mStatusBar, )
        self.mTaskManagerButton.setFont(statusBarFont)
        self.mStatusBar.addPermanentWidget(self.mTaskManagerButton, 10, QgsStatusBar.Anchor.AnchorLeft)
        self.mTaskManagerButton.clicked.connect(lambda *args: self.ui.dockTaskManager.raise_())
        # self.mMapLayerStore: EOTimeSeriesViewerProject = self.mapWidget().mapLayerStore()

        mvd: MapViewDock = self.ui.dockMapViews
        tswidget: TimeSeriesWidget = self.ui.dockTimeSeries.timeSeriesWidget()
        mw: MapWidget = self.ui.mMapWidget

        if not isinstance(mvd, MapViewDock):
            raise TypeError(f'Expected mvd to be MapViewDock, got {type(mvd).__name__}')
        if not isinstance(mw, MapWidget):
            raise TypeError(f'Expected mw to be MapWidget, got {type(mw).__name__}')
        if not isinstance(tswidget, TimeSeriesWidget):
            raise TypeError(f'Expected tswidget to be TimeSeriesWidget, got {type(tswidget).__name__}')

        self._projectConnections = []
        self.ui.sigAboutToBeClosed.connect(self.beforeClose)

        import qgis.utils
        if not isinstance(qgis.utils.iface, QgisInterface):
            raise TypeError('Expected qgis.utils.iface to be QgisInterface')
        QgsApplication.instance().messageLog().messageReceived.connect(self.logMessage)

        # self.mapLayerStore().addMapLayer(self.ui.dockSpectralLibrary.speclib())

        # self.mPostDataLoadingArgs: dict = dict()

        self.mVectorLayerTools: EOTSVVectorLayerTools = EOTSVVectorLayerTools()
        self.mVectorLayerTools.sigMessage.connect(lambda msg, level: self.logMessage(msg, LOG_MESSAGE_TAG, level))
        self.mVectorLayerTools.sigPanRequest.connect(self.setSpatialCenter)
        self.mVectorLayerTools.sigZoomRequest.connect(self.setSpatialExtent)
        self.mVectorLayerTools.sigEditingStarted.connect(self.updateCurrentLayerActions)
        self.mVectorLayerTools.sigFocusVisibility.connect(self.focusTimeSeriesDateVisibility)
        self.mVectorLayerTools.sigFlashFeatureRequest.connect(self.flashFeatures)
        # Save reference to the QGIS interface

        # init empty time series
        self.mTimeSeries = TimeSeries()
        self.mTimeSeries.setDateTimePrecision(DateTimePrecision.Day)
        self.mSpatialMapExtentInitialized = False
        self.mTemporalProfileLayerInitialized = False
        self.mTimeSeries.sigTimeSeriesDatesAdded.connect(self.onTimeSeriesChanged)
        self.mTimeSeries.sigTimeSeriesDatesRemoved.connect(self.onTimeSeriesChanged)
        self.mTimeSeries.sigSensorAdded.connect(self.onSensorAdded)

        tswidget.setTimeSeries(self.mTimeSeries)
        self.ui.dockSensors.setTimeSeries(self.mTimeSeries)

        mw.setTimeSeries(self.mTimeSeries)
        # mvd.setTimeSeries(self.mTimeSeries)
        mvd.setMapWidget(mw)

        self.profileDock: TemporalProfileDock = self.ui.dockProfiles
        self.profileDock.setTimeSeries(self.mTimeSeries)
        self.profileDock.setVectorLayerTools(self.mVectorLayerTools)
        self.profileDock.layerAttributeTableRequest.connect(self.showAttributeTables)

        def onSetCurrentDate(date, mode):
            self.setCurrentDate(date, mode)
            self.profileDock.setMapDateRange(*self.mapWidget().currentDateRange())

        self.profileDock.sigMoveToDate.connect(onSetCurrentDate)

        self.profileDock.setProject(self.project())

        mw.sigDateRangeChanged.connect(self.profileDock.setMapDateRange)

        # mw.sigSpatialExtentChanged.connect(self.timeSeries().setCurrentSpatialExtent)
        mw.sigVisibleDatesChanged.connect(self.timeSeries().setVisibleDates)
        mw.sigMapViewAdded.connect(self.onMapViewAdded)
        mw.sigCurrentLocationChanged[QgsCoordinateReferenceSystem, QgsPointXY].connect(
            lambda crs, pt, canvas=mw: self.setCurrentLocation(SpatialPoint(crs, pt),
                                                               mapCanvas=mw.currentMapCanvas()))
        mw.sigCurrentLayerChanged.connect(self.updateCurrentLayerActions)
        mw.sigCurrentLayerChanged.connect(self._syncLayerStyling)
        mw.sigMapViewActivated.connect(self._syncLayerStyling)
        mw.sigMapViewsChanged.connect(self._syncLayerStyling)
        mw.sigMapsPerMapViewChanged.connect(self._syncLayerStyling)
        mw.sigVisibleDatesChanged.connect(self._syncLayerStyling)
        mw.sigCanvasLayersChanged.connect(self._syncLayerStyling)
        self._syncLayerStyling()
        # mw.sigCurrentDateChanged.connect(self.sigCurrentDateChanged)
        mw.sigCurrentDateChanged.connect(tswidget.setCurrentDate)
        mw.sigFilesDropped.connect(self.addTimeSeriesImages)
        self.ui.optionSyncMapCenter.toggled.connect(self.mapWidget().setSyncWithQGISMapCanvas)
        tb = self.ui.toolBarTimeControl
        if not isinstance(tb, QToolBar):
            raise TypeError(f'Expected tb to be QToolBar, got {type(tb).__name__}')
        tb.addAction(mw.actionFirstDate)
        tb.addAction(mw.actionBackwardFast)
        tb.addAction(mw.actionBackward)
        tb.addAction(mw.actionForward)
        tb.addAction(mw.actionForwardFast)
        tb.addAction(mw.actionLastDate)

        tstv: TimeSeriesTreeView = tswidget.timeSeriesTreeView()
        if not isinstance(tstv, TimeSeriesTreeView):
            raise TypeError(f'Expected tstv to be TimeSeriesTreeView, got {type(tstv).__name__}')
        tstv.sigMoveToDate.connect(self.setCurrentDate)
        tstv.sigMoveToSource.connect(self.setCurrentSource)
        tstv.sigMoveToExtent.connect(self.setSpatialExtent)
        tstv.sigSetMapCrs.connect(self.setCrs)
        self.mCurrentMapLocation = None
        self.mCurrentMapSpectraLoading = 'TOP'

        self.ui.actionLockMapPanelSize.toggled.connect(self.lockCentralWidgetSize)

        def initMapToolAction(action: QAction, key: MapTools):
            if not isinstance(action, QAction):
                raise TypeError(f'Expected action to be QAction, got {type(action).__name__}')
            if not isinstance(key, MapTools):
                raise TypeError(f'Expected key to be MapTools, got {type(key).__name__}')

            action.triggered.connect(lambda: self.setMapTool(key))
            action.setProperty('eotsv/maptoolkey', key)
            self.ui.registerMapToolAction(action)

        initMapToolAction(self.ui.actionPan, MapTools.Pan)
        initMapToolAction(self.ui.actionZoomIn, MapTools.ZoomIn)
        initMapToolAction(self.ui.actionZoomOut, MapTools.ZoomOut)
        initMapToolAction(self.ui.actionZoomPixelScale, MapTools.ZoomPixelScale)
        initMapToolAction(self.ui.actionZoomFullExtent, MapTools.ZoomFull)
        initMapToolAction(self.ui.actionIdentify, MapTools.CursorLocation)

        initMapToolAction(self.ui.mActionSelectFeatures, MapTools.SelectFeature)
        if not isinstance(self.ui.mActionSelectFeatures, QAction):
            raise TypeError('Expected self.ui.mActionSelectFeatures to be QAction')
        initMapToolAction(self.ui.mActionAddFeature, MapTools.AddFeature)

        self.ui.mActionZoomToLayer.triggered.connect(self.onZoomToLayer)
        self.ui.mActionOpenTable.triggered.connect(self.onOpenTable)

        self.ui.optionSelectFeaturesRectangle.triggered.connect(self.onSelectFeatureOptionTriggered)
        self.ui.optionSelectFeaturesPolygon.triggered.connect(self.onSelectFeatureOptionTriggered)
        self.ui.optionSelectFeaturesFreehand.triggered.connect(self.onSelectFeatureOptionTriggered)
        self.ui.optionSelectFeaturesRadius.triggered.connect(self.onSelectFeatureOptionTriggered)
        self.ui.mActionDeselectFeatures.triggered.connect(self.deselectFeatures)

        self.ui.mActionPasteLayerStyle.triggered.connect(self.onPasteLayerStyle)
        self.ui.mActionCopyLayerStyle.triggered.connect(self.onCopyLayerStyle)

        m = QMenu()
        m.addAction(self.ui.optionSelectFeaturesRectangle)
        m.addAction(self.ui.optionSelectFeaturesPolygon)
        m.addAction(self.ui.optionSelectFeaturesFreehand)
        m.addAction(self.ui.optionSelectFeaturesRadius)

        self.ui.mActionSelectFeatures.setMenu(m)

        def onEditingToggled(b: bool):
            layer = self.currentLayer()
            if b:
                self.mVectorLayerTools.startEditing(layer)
            else:
                self.mVectorLayerTools.stopEditing(layer, True)

        self.ui.mActionToggleEditing.toggled.connect(onEditingToggled)

        # create edit toolbar
        tb = self.ui.toolBarVectorFeatures
        if not isinstance(tb, QToolBar):
            raise TypeError(f'Expected tb to be QToolBar, got {type(tb).__name__}')

        # set default map tool
        self.ui.actionPan.toggle()
        self.ui.dockCursorLocation.sigLocationRequest.connect(self.ui.actionIdentifyCursorLocationValues.trigger)
        # self.ui.dockCursorLocation.mLocationInfoModel.setNodeExpansion(CursorLocationInfoModel.ALWAYS_EXPAND)
        self.ui.actionAddMapView.triggered.connect(mw.createMapView)
        self.ui.actionAddTSD.triggered.connect(lambda: self.addTimeSeriesImages(None))
        self.ui.actionAddVectorData.triggered.connect(lambda: self.addVectorData())
        self.ui.actionCreateSpectralLibrary.triggered.connect(self.createSpectralLibrary)
        self.ui.actionAddSubDatasets.triggered.connect(self.openAddSubdatasetsDialog)
        self.ui.actionCreateTemporalProfileLayer.triggered.connect(self.createTemporalProfileLayer)
        self.ui.actionReadTemporalProfiles.triggered.connect(self.loadTemporalProfilesForPoints)

        # see https://sentinel.esa.int/web/sentinel/user-guides/sentinel-2-msi/data-formats/xsd
        self.ui.actionAddSentinel2.triggered.connect(
            lambda: self.openAddSubdatasetsDialog(
                title='Open Sentinel-2 Datasets', filter='XML (*MTD_MSIL*.xml);;SAFE Format (*.SAFE.zip)'))

        self.ui.actionRemoveTSD.triggered.connect(
            lambda: self.mTimeSeries.removeTSDs(tswidget.selectedTimeSeriesDates()))
        self.ui.actionRefresh.triggered.connect(mw.refresh)
        self.ui.actionLoadTS.triggered.connect(lambda *args: self.loadTimeSeriesDefinition())
        self.ui.actionClearTS.triggered.connect(self.clearTimeSeries)
        self.ui.actionSaveTS.triggered.connect(
            lambda *args: self.saveTimeSeriesDefinition())
        self.ui.actionAddTSExample.triggered.connect(lambda: self.loadExampleTimeSeries())
        self.ui.actionLoadTimeSeriesStack.triggered.connect(self.loadTimeSeriesStack)
        self.ui.actionAddFORCEProducts.triggered.connect(self.loadFORCEProducts)
        # self.ui.actionShowCrosshair.toggled.connect(mw.setCrosshairVisibility)
        self.ui.actionExportMapsToImages.triggered.connect(lambda: self.exportMapsToImages())

        self.ui.mActionLayerProperties.triggered.connect(self.onShowLayerProperties)
        from qgis.utils import iface
        self.ui.actionLoadProject.triggered.connect(iface.actionOpenProject().trigger)
        self.ui.actionReloadProject.triggered.connect(self.reloadProject)
        self.ui.actionSaveProject.triggered.connect(iface.actionSaveProject().trigger)

        # self.profileDock.actionLoadProfileRequest.triggered.connect(self.activateIdentifyTemporalProfileMapTool)

        # connect buttons with actions
        self.ui.actionAbout.triggered.connect(lambda: AboutDialogUI(self.ui).exec())

        self.ui.actionSettings.triggered.connect(self.showSettingsDialog)

        self.ui.actionShowOnlineHelp.triggered.connect(lambda: webbrowser.open(DOCUMENTATION))

        # self.processingToolbox().executeWithGui.connect(self.executeAlgorithm)

        # SLW: SpectralLibraryWidget = self.ui.dockSpectralLibrary.spectralLibraryWidget()
        # SLW.setVectorLayerTools(self.mVectorLayerTools)
        # add time-specific fields
        # sl = self.spectralLibrary()

        # self.mMapLayerStore.addMapLayer(sl)

        # temporalProfileLayer = self.profileDock.temporalProfileLayer()
        # temporalProfileLayer.setName('EOTS Temporal Profiles')
        # self.mapLayerStore().addMapLayer(temporalProfileLayer)

        # eotimeseriesviewer.labeling.MAP_LAYER_STORES.append(self.mapLayerStore())
        eotimeseriesviewer.labeling.editorconfig.registerLabelShortcutEditorWidget()
        self.applySettings()

        self.initQGISConnection()

        for toolBar in self.ui.findChildren(QToolBar):
            fixMenuButtons(toolBar)

        self.connectProject()

    def connectProject(self):
        """Connect the viewer to the current QGIS project once."""
        if self._projectConnections:
            return

        project = QgsProject.instance()
        self._projectConnections = [
            project.layersWillBeRemoved.connect(self.onLayersWillBeRemoved),
            project.writeProject.connect(self.onWriteProject),
            project.readProject.connect(self.onReadProject),
        ]

    def disconnectProject(self):
        """Remove only the connections created by connectProject."""
        for connection in self._projectConnections:
            QObject.disconnect(connection)
        self._projectConnections.clear()

    def mapCanvas(self) -> Optional[MapCanvas]:
        """
        Returns the 1st shown map canvas
        :return:
        """
        for c in self.mapWidget().mapCanvases():
            return c
        return None

    def executeAlgorithm(self, alg_id):
        # processingPlugin = qgis.utils.plugins.get('processing', ProcessingPlugin(iface))

        # processingPlugin.executeAlgorithm(alg_id, parent, in_place=in_place, as_batch=as_batch)
        # config = {}
        # alg = QgsApplication.instance().processingRegistry().createAlgorithmById(alg_id, config)

        return None

    def taskManager(self) -> QgsTaskManager:
        return self.mTaskManager

    def onClose(self):
        logger.debug('Close EOTSV')

        EOTimeSeriesViewer._instance = None
        self.mapWidget().onClose()

    def applyAllVisualChanges(self):
        tm = QgsApplication.taskManager()
        logger.debug('Wait for QgsTaskManager to finish all tasks...\r')
        while any(tm.activeTasks()):
            QgsApplication.processEvents()
        QApplication.processEvents()
        while self.mapWidget().mMapRefreshBlock:
            QApplication.processEvents()
        self.mapWidget().timedRefresh()
        while any(tm.activeTasks()):
            QgsApplication.processEvents()
        QApplication.processEvents()

    def asMap(self) -> dict:

        dockInfos = dict()
        for dock in self.ui.findChildren(QDockWidget):
            dock: QDockWidget
            n = dock.windowTitle()
            dockInfos[n] = {
                'floating': dock.isFloating(),
                'visible': dock.isVisibleTo(dock.parent()),
                'size': [dock.width(), dock.height()]
            }

        g: QRect = self.ui.geometry()
        mainWindow = {
            'geometry': [g.x(), g.y(), g.width(), g.height()],
            'docks': dockInfos,
        }

        d = {'MainWindow': mainWindow,
             'TimeSeries': self.timeSeries().asMap(),
             'MapWidget': self.mapWidget().asMap()}

        return d

    def fromMap(self, map_data: dict, feedback: QgsProcessingFeedback = QgsProcessingFeedback()):

        multistep = QgsProcessingMultiStepFeedback(2, feedback)
        multistep.setCurrentStep(1)

        ts_data = map_data.get('TimeSeries', None)
        if ts_data:
            self.timeSeries().fromMap(ts_data, clear=True, feedback=multistep)
        multistep.setCurrentStep(2)
        self.mapWidget().fromMap(map_data.get('MapWidget'), feedback=multistep)

        if mainWindow := map_data.get('MainWindow'):

            if dockInfos := mainWindow.get('docks'):
                dockInfos: Dict[str, dict]
                for dock in self.ui.findChildren(QDockWidget):
                    dock: QDockWidget
                    dockTitle = dock.windowTitle()
                    if dockInfo := dockInfos.get(dockTitle):

                        dock.setFloating(dockInfo.get('floating', dock.isFloating()))
                        dock.setVisible(dockInfo.get('visible', dock.isVisible()))
                        if bSize := dockInfo.get('size'):
                            dock.resize(*bSize)
                        # dock.set(dockInfo.get('isFloating', dock.isFloating()))

            if g := mainWindow.get('geometry'):
                self.ui.setGeometry(QRect(*g))
                QApplication.processEvents()
                if self.ui.height() != g[-1]:
                    raise RuntimeError('Window height does not match saved geometry')

    def asJson(self) -> str:
        return json.dumps(self.asMap(), ensure_ascii=False)

    def fromJson(self, jsonText: str, feedback: QgsProcessingFeedback = None):

        data = json.loads(jsonText)

        if isinstance(data, dict):
            self.fromMap(data, feedback=feedback)

    def onWriteProject(self, dom: QDomDocument):

        node: QDomElement = dom.createElement('EOTSV')
        root = dom.documentElement()
        cdata: QDomCDATASection = dom.createCDATASection(self.asJson())
        jsonNode = dom.createElement('jsonSettings')
        jsonNode.appendChild(cdata)
        node.appendChild(jsonNode)
        root.appendChild(node)

    def onCopyLayerStyle(self, *args):
        lyr = self.currentLayer()
        if isinstance(lyr, QgsMapLayer):
            pasteStyleToClipboard(lyr)

    def onPasteLayerStyle(self, *args):
        lyr = self.currentLayer()
        if isinstance(lyr, QgsMapLayer):
            pasteStyleFromClipboard(lyr)
        # s = ""

    def onCurrentDateChanged(self, date):
        tp_dock = self.temporalProfileDock()
        if isinstance(tp_dock, TemporalProfileDock):
            d0, d1 = self.mapWidget().currentDateRange()
            if isinstance(d0, QDateTime):
                tp_dock.setMapDateRange(d0, d1)

    def onReadProject(self, doc: QDomDocument) -> bool:
        """
        Reads images and visualization settings from a QgsProject QDomDocument
        :param doc: QDomDocument
        :return: bool
        """
        if not isinstance(doc, QDomDocument):
            return False

        root = doc.documentElement()
        node = root.firstChildElement('EOTSV')

        # if isinstance(sender, QgsProject):
        #    print(f'# READ_PROJECT: {id(sender)} {sender.fileName()}')
        #    print(f'# READ_PROJECT: {id(sender)} {sender.fileName()}')

        if node.nodeName() == 'EOTSV':

            class MyProgress(QgsProcessingFeedback):

                textChanged = pyqtSignal(str)

                def __init__(self, *args, **kwds):
                    super().__init__(*args, **kwds)

                def setProgressText(self, text):
                    super().setProgressText(text)
                    self.textChanged.emit(text)

            # dialog = self._createProgressDialog(title='Load Project')
            # dialog.setMinimumDuration(1)
            # dialog.setWindowModality(Qt.WindowModal)
            # dialog.setRange(0, 100)
            # dialog.setValue(0)
            feedback = MyProgress()

            def onProgress(v):
                pass
                # dialog.setValue(int(v))

            feedback.progressChanged.connect(onProgress)
            # feedback.textChanged.connect(dialog.setLabelText)
            # dialog.canceled.connect(feedback.cancel)

            try:

                mapviews = self.mapViews()

                for mv in mapviews:
                    self.mapWidget().removeMapView(mv)
                # dialog.setValue(35)
                jsonText = node.firstChildElement('jsonSettings').text()

                data = json.loads(jsonText)
                ts_data = data.get('TimeSeries', None)
                if ts_data:
                    n_sen = len(ts_data.get('sensors', []))
                    n_src = len(ts_data.get('sources', []))
                    result = QMessageBox.question(self.ui, 'Read Project data',
                                                  f'Load time series with<br>'
                                                  f'{n_src} rasters <br>from {n_sen} sensors?')
                    if result == QMessageBox.StandardButton.Yes:
                        self.timeSeries().clear()
                    else:
                        data.pop('TimeSeries')
                self.fromMap(data, feedback=feedback)
                # self.fromJson(jsonText, feedback=feedback)
            except Exception as ex:
                if True:
                    raise ex
                print(ex, file=sys.stderr)

            # dialog.setValue(100)
            # dialog.close()

        return True

    def reloadProject(self, *args):

        proj: QgsProject = QgsProject.instance()
        path = proj.fileName()
        if os.path.isfile(path):
            archive = None
            if QgsZipUtils.isZipFile(path):
                archive = QgsProjectArchive()
                archive.unzip(path)
                path = archive.projectFile()

            file = QFile(path)

            doc = QDomDocument('qgis')
            doc.setContent(file)
            self.onReadProject(doc)

            if isinstance(archive, QgsProjectArchive):
                archive.clearProjectFile()

    def onLayersWillBeRemoved(self, layers):
        ids: List[str] = []
        for lyr in layers:
            if isinstance(lyr, QgsMapLayer):
                ids.append(lyr.id())
            elif isinstance(lyr, str):
                ids.append(lyr)

        to_remove = []
        for d in self.ui.findChildren(SpectralLibraryDockWidget):
            if not isinstance(d, SpectralLibraryDockWidget):
                raise TypeError(f'Expected d to be SpectralLibraryDockWidget, got {type(d).__name__}')
            if isinstance(d.speclib(), QgsVectorLayer) and d.speclib().id() in ids:
                to_remove.append(d)

        for d in self.ui.findChildren(LabelDockWidget):
            if not isinstance(d, LabelDockWidget):
                raise TypeError(f'Expected d to be LabelDockWidget, got {type(d).__name__}')
            if isinstance(d.vectorLayer(), QgsVectorLayer) and d.vectorLayer().id() in ids:
                to_remove.append(d)

        for d in to_remove:
            self.ui.removeDockWidget(d)

    def onPostDataLoading(self):
        """
        Handles actions that can be applied on a filled time series only, i.e. after sigLoadingTaskFinished was called.
        """
        # if 'mapDate' in self.mPostDataLoadingArgs.keys():
        #     s = ""
        #     mapDate = self.mPostDataLoadingArgs.pop('mapDate')
        #     tsd = self.timeSeries().tsd(mapDate, None)
        #     if isinstance(tsd, TimeSeriesDate):
        #         self.setCurrentDate(tsd)

        self.timeSeries().sigLoadingTaskFinished.disconnect(self.onPostDataLoading)

    def lockCentralWidgetSize(self, b: bool):
        """
        Locks or release the current central widget size
        :param b:
        """
        w = self.ui.centralWidget()

        size = w.size()
        if b:
            w.setSizePolicy(QSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed))
            w.setMinimumSize(size)
        else:
            w.setSizePolicy(QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred))
            w.setMinimumSize(0, 0)

    def sensors(self) -> List[SensorInstrument]:
        """
        Returns the list of Sensors
        :return: [list-of-Sensors]
        """
        return self.mTimeSeries.sensors()

    def activateIdentifyTemporalProfileMapTool(self, *args):
        """
        Activates the collection of temporal profiles
        """
        self.ui.actionIdentify.trigger()
        self.ui.optionIdentifyTemporalProfile.setChecked(True)

    def activateIdentifySpectralProfileMapTool(self, *args):
        """
        Activates the collection of spectral profiles
        """
        self.ui.actionIdentify.trigger()
        self.ui.optionIdentifySpectralProfile.setChecked(True)

    def _createProgressDialog(self, title='Load Data') -> QProgressDialog:
        """
        Creates a QProgressDialog to load image data
        :return: QProgressDialog
        """
        progressDialog = QProgressDialog(self.ui)
        progressDialog.setWindowTitle(title)
        progressDialog.setMinimumDuration(500)
        progressDialog.setValue(0)
        progressDialog.setWindowFlags(progressDialog.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        return progressDialog

    def deselectFeatures(self):
        """
        Removes all feature selections (across all map canvases)
        """
        for canvas in self.mapCanvases():
            if not isinstance(canvas, QgsMapCanvas):
                raise TypeError(f'Expected canvas to be QgsMapCanvas, got {type(canvas).__name__}')
            for vl in [layer for layer in canvas.layers() if isinstance(layer, QgsVectorLayer)]:
                if not isinstance(vl, QgsVectorLayer):
                    raise TypeError(f'Expected vl to be QgsVectorLayer, got {type(vl).__name__}')
                vl.removeSelection()

    def exportMapsToImages(self,
                           path: Union[None, str, Path] = None,
                           format: str = 'PNG'):
        """
        Exports the map canvases to local images.
        :param path: directory to save the images in
        :param format: raster format, e.g. 'PNG' or 'JPG'
        """
        import string

        if path is None:
            d = SaveAllMapsDialog()

            path = EOTSVSettingsManager.settings().dirScreenShots
            if isinstance(path, str):
                d.setDirectory(path)

            if d.exec() != QDialog.DialogCode.Accepted:
                # s = ""
                return

            format = d.fileType().lower()
            path = d.directory()

        else:
            format = format.lower()

        path = Path(path)

        mapCanvases = self.mapCanvases()
        n = len(mapCanvases)
        progressDialog = self._createProgressDialog(title='Save Map Images...')
        progressDialog.setRange(0, n)

        valid_chars = "-_.() {}{}".format(string.ascii_letters, string.digits)

        for i, mapCanvas in enumerate(mapCanvases):
            if progressDialog.wasCanceled():
                return

            if not isinstance(mapCanvas, MapCanvas):
                raise TypeError(f'Expected mapCanvas to be MapCanvas, got {type(mapCanvas).__name__}')
            mapCanvas.timedRefresh()
            tsd = mapCanvas.tsd()
            if not isinstance(tsd, TimeSeriesDate):
                continue
            mv = mapCanvas.mapView()
            if not isinstance(mv, MapView):
                raise TypeError(f'Expected mv to be MapView, got {type(mv).__name__}')
            mapCanvas.waitWhileRendering()
            imgPath = '{}.{}.{}'.format(tsd.dtg(), mv.title(), format)

            imgPath = ''.join(c for c in imgPath if c in valid_chars)
            imgPath = imgPath.replace(' ', '_')
            imgPath = os.path.join(path, imgPath)

            mapCanvas.saveAsImage(imgPath, None, format)
            progressDialog.setValue(i + 1)
            progressDialog.setLabelText('{}/{} maps saved'.format(i + 1, n))

            if progressDialog.wasCanceled():
                return

        settings = EOTSVSettingsManager.settings()
        if settings.dirScreenShots != path:
            settings.dirScreenShots = path
            EOTSVSettingsManager.saveSettings(settings)

    def onMapViewAdded(self, mapView: MapView):
        """

        :param mapView:
        :return:
        """
        # mapView.addLayer(self.profileDock.temporalProfileLayer())
        mapView.addSpectralProfileLayers()

        if len(self.mapViews()) == 1:
            mapView.setMapInfoExpression("@map_date + '\n' + @map_sensor")

    def attributeTableDockWidgets(self) -> List[LabelDockWidget]:
        return self.ui.findChildren(LabelDockWidget)

    def spectralLibraryDockWidgets(self) -> List[SpectralLibraryDockWidget]:
        return self.ui.findChildren(SpectralLibraryDockWidget)

    def spectralLibraryWidgets(self) -> List[SpectralLibraryWidget]:
        return [dw.spectralLibraryWidget() for dw in self.spectralLibraryDockWidgets()]

    def spectralLibraries(self) -> List[QgsVectorLayer]:
        """
        Returns existing spectral libraries
        :return: SpectraLibrary
        """
        return [lyr for lyr in self.project().mapLayers().values() if is_spectral_library(lyr)]

    def openAddSubdatasetsDialog(self, *args,
                                 title: str = 'Open Subdatasets',
                                 filter: str = '*.*'):

        from .qgispluginsupport.qps.subdatasets import SubDatasetSelectionDialog
        d = SubDatasetSelectionDialog(providers=['gdal'])
        d.setStorageMode(QgsFileWidget.StorageMode.GetMultipleFiles)
        d.setWindowTitle(title)
        d.setFileFilter(filter)
        d.exec()
        if d.result() == QDialog.DialogCode.Accepted:
            details = d.selectedSublayerDetails()
            if len(details) > 0:
                self.addTimeSeriesImages(details)

    def beforeClose(self):
        self._stopTasks()

        self.disconnectProject()
        self.ui.dockLayerStyling.setMapLayer(None)

        self.mapWidget().close()

        for d in self.ui.findChildren(SpectralLibraryDockWidget):
            self.removeDockWidget(d)
        for d in self.ui.findChildren(LabelDockWidget):
            self.removeDockWidget(d)
        self.project().removeAllMapLayers()
        EOTimeSeriesViewer._instance = None

    def close(self):
        self.beforeClose()
        self.ui.close()

    def _stopTasks(self):

        tm: QgsTaskManager = QgsApplication.taskManager()
        while (tm.count()) > 0:

            for task in tm.tasks():
                if isinstance(task, EOTSVTask):
                    task.cancel()
            QgsApplication.instance().processEvents()
        # s = ""

    def browserModel(self):
        return None

    def mainWindow(self):
        return self.ui

    def activeLayer(self):
        return self.currentLayer()

    def setActiveLayer(self, layer: QgsMapLayer):
        self.setCurrentLayer(layer)

    def actionCopyLayerStyle(self) -> QAction:
        return self.ui.mActionCopyLayerStyle

    def actionOpenTable(self) -> QAction:
        return self.ui.mActionOpenTable

    def actionZoomActualSize(self) -> QAction:
        return self.ui.actionZoomPixelScale

    def actionZoomFullExtent(self) -> QAction:
        return self.ui.actionZoomFullExtent

    def actionZoomToLayer(self) -> QAction:
        return self.ui.mActionZoomToLayer

    def actionZoomIn(self) -> QAction:
        return self.ui.actionZoomIn

    def actionZoomOut(self) -> QAction:
        return self.ui.actionZoomOut

    def actionPasteLayerStyle(self) -> QAction:
        return self.ui.mActionPasteLayerStyle

    def actionLayerProperties(self) -> QAction:
        return self.ui.mActionLayerProperties

    def actionToggleEditing(self) -> QAction:
        return self.ui.mActionToggleEditing

    def setCurrentLayer(self, layer: QgsMapLayer):
        self.mapWidget().setCurrentLayer(layer)
        self.updateCurrentLayerActions()

    def crs(self) -> QgsCoordinateReferenceSystem:
        return self.mapWidget().crs()

    def setCurrentSource(self, tss: TimeSeriesSource):
        """
        Moves the map view to a TimeSeriesSource
        """
        tss = self.timeSeries().findSource(tss)
        if isinstance(tss, TimeSeriesSource):
            self.ui.mMapWidget.setCurrentDate(tss.timeSeriesDate())

            ext = tss.spatialExtent().toCrs(self.crs())
            # set to new extent, but do not change the EOTSV CRS
            if isinstance(ext, SpatialExtent):
                self.setSpatialExtent(ext)
            else:
                # we cannot transform the coordinate. Try to set the EOTSV center only
                center = tss.spatialExtent().spatialCenter().toCrs(self.crs())
                if isinstance(center, SpatialPoint):
                    self.setSpatialCenter(center)
                else:
                    # last resort: we need to change the EOTSV Projection
                    self.setSpatialExtent(tss.spatialExtent())

    def moveTo(self, date: QDateTime = None,
               geometry: Union[SpatialPoint, SpatialExtent] = None):

        # set geometry first, e.g. on zoom operations
        if isinstance(geometry, SpatialPoint):
            self.setSpatialCenter(geometry)
        elif isinstance(geometry, SpatialExtent):
            self.setSpatialExtent(geometry)
        elif geometry is not None:
            print('Unsupported moveTo action')

        # set temporal subset, i.e. current date
        if date:
            self.setCurrentDate(date)

    def setCurrentDate(self, tsd: TimeSeriesDate, mode: str = 'center', show_if_hidden: bool = True):
        """
        Moves the viewport of the scroll window to a specific TimeSeriesDate
        :param show_if_hidden:
        :param tsd:  TimeSeriesDate or numpy.datetime64
        """
        tsd = self.timeSeries().findDate(tsd)
        if isinstance(tsd, TimeSeriesDate):
            if show_if_hidden:
                self.mTimeSeries.setSourceVisibility([tsd], b=True)
            self.ui.mMapWidget.setCurrentDate(tsd, mode)

    def mapCanvases(self) -> List[MapCanvas]:
        """
        Returns all MapCanvases of the spatial visualization
        :return: [list-of-MapCanvases]
        """
        return self.ui.mMapWidget.mapCanvases()

    def project(self) -> QgsProject:
        """
        Returns the EOTSV project, which is used to store internal layers.
        """
        return self.mapWidget().project()

    def onOpenTable(self):
        c = self.currentLayer()
        if isinstance(c, QgsVectorLayer):
            self.showAttributeTable(c)

    def onZoomToLayer(self):

        c = self.currentLayer()
        if isinstance(c, QgsMapLayer):
            self.setSpatialExtent(SpatialExtent.fromLayer(c))

    def onMoveToFeature(self, layer: QgsMapLayer, feature: QgsFeature):
        """
        Move the spatial center of map visualization to `feature`.
        :param layer: QgsMapLayer
        :param feature: QgsFeature
        """
        g = feature.geometry()
        if isinstance(g, QgsGeometry):
            c = g.centroid()
            x, y = c.asPoint()
            crs = layer.crs()
            center = SpatialPoint(crs, x, y)
            self.ui.mMapWidget.setSpatialCenter(center)
            self.ui.actionRefresh.trigger()

    def onSelectFeatureOptionTriggered(self):

        a = self.sender()
        m = self.ui.mActionSelectFeatures.menu()
        if isinstance(a, QAction) and isinstance(m, QMenu) and a in m.actions():
            for ca in m.actions():
                if not isinstance(ca, QAction):
                    raise TypeError(f'Expected ca to be QAction, got {type(ca).__name__}')
                if ca == a:
                    self.ui.mActionSelectFeatures.setIcon(a.icon())
                    self.ui.mActionSelectFeatures.setToolTip(a.toolTip())
                ca.setChecked(ca == a)
        self.setMapTool(MapTools.SelectFeature)

    def onSelectFeatureTriggered(self):
        self.setMapTool(MapTools.SelectFeature)

    def initQGISConnection(self):
        """
        Initializes interactions between TimeSeriesViewer and the QGIS instances
        :return:
        """
        iface = qgis.utils.iface
        if not isinstance(iface, QgisInterface):
            raise TypeError(f'Expected iface to be QgisInterface, got {type(iface).__name__}')

        self.ui.actionImportExtent.triggered.connect(
            lambda: self.setSpatialExtent(SpatialExtent.fromMapCanvas(iface.mapCanvas())))
        self.ui.actionImportCenter.triggered.connect(
            lambda: self.setSpatialCenter(SpatialPoint.fromMapCanvasCenter(iface.mapCanvas())))

        def setQGISCenter(*args):
            c = iface.mapCanvas()
            if isinstance(c, QgsMapCanvas):
                c.setCenter(self.spatialCenter().toCrs(c.mapSettings().destinationCrs()))
                c.refresh()

        def setQGISExtent(*args):
            c = iface.mapCanvas()
            if isinstance(c, QgsMapCanvas):
                c.setExtent(self.spatialExtent().toCrs(c.mapSettings().destinationCrs()))
                c.refresh()

        self.ui.actionExportExtent.triggered.connect(setQGISExtent)
        self.ui.actionExportCenter.triggered.connect(setQGISCenter)

        self.mapWidget().setCrs(iface.mapCanvas().mapSettings().destinationCrs())

    def onShowLayerProperties(self,
                              lyr: Union[None, str, QgsMapLayer] = None,
                              canvas: Optional[QgsMapCanvas] = None):

        if isinstance(lyr, str):
            lyr = self.project().mapLayer(lyr)

        if not isinstance(lyr, QgsMapLayer):
            lyr = self.currentLayer()
            canvas = self.currentMapCanvas()

        # in any case, replace a mockup layer with a real layer instance
        # to let the properties dialog make image stats calculations on real images
        if isinstance(lyr, QgsRasterLayer) and lyr.isValid() and (
            lyr.dataProvider().name() == SensorMockupDataProvider.__name__
        ):
            sid = lyr.source()

            newLyr = None
            for mv in self.mapViews():
                if lyr not in mv.sensorProxyLayers():
                    continue
                for sLyr in mv.sensorLayers(sid):
                    newLyr = sLyr
                    break
            if newLyr is None:
                # find
                for tsd in self.timeSeries():
                    if tsd.sensor().id() == sid:
                        for tss in tsd.sources():
                            newLyr = tss.asRasterLayer(True)
                            break
                    if newLyr:
                        break
            if newLyr:
                lyr = newLyr

        if isinstance(lyr, QgsMapLayer):
            if not isinstance(canvas, QgsMapCanvas) or lyr not in canvas.layers():
                canvas = QgsMapCanvas()
                canvas.setDestinationCrs(lyr.crs())
                canvas.setExtent(lyr.extent())
                canvas.setLayers([lyr])

            showLayerPropertiesDialog(lyr,
                                      canvas=canvas,
                                      messageBar=self.messageBar(),
                                      useQGISDialog=False, modal=True)

    def showSettingsDialog(self):
        from qgis.utils import iface
        d = iface.showOptionsDialog(currentPage=EOTSVSettingsWidgetFactory.defaultObjectName)
        if isinstance(d, QDialog):
            d.exec()

    def applySettings(self):
        """
        Reads the EOTSVSettings object and applies its values to related widgets
        """

        # the default values
        settings = EOTSVSettingsManager.settings()
        self.mTimeSeries.setDateTimePrecision(settings.dateTimePrecision)
        self.mTimeSeries.setSensorMatching(settings.sensorMatching)

        sensorSpecs = settings.sensorSpecifications
        sensors = dict()
        for s in self.sensors():
            sensors[s.id()] = s

        for sid, specs in sensorSpecs.items():
            if not isinstance(sid, str):
                raise TypeError(f'Expected sid to be str, got {type(sid).__name__}')
            if not isinstance(specs, dict):
                raise TypeError(f'Expected specs to be dict, got {type(specs).__name__}')
            sensor = sensors.get(sid)
            if isinstance(sensor, SensorInstrument):
                if 'name' in specs.keys():
                    sensor.setName(specs['name'])

        if settings.mapUpdateInterval > 0:
            self.ui.mMapWidget.mMapRefreshTimer.start(settings.mapUpdateInterval)

    # def processingToolbox(self) -> processing.gui.ProcessingToolbox.ProcessingToolbox:
    #    return self.ui.dockProcessingToolbox

    def setMapTool(self, mapToolKey, *args, **kwds):
        """
        Sets the active QgsMapTool for all canvases know to the EOTSV.
        :param mapToolKey: str, see MapTools documentation
        :param args:
        :param kwds:
        :return:
        """

        if mapToolKey == MapTools.SelectFeature:
            if self.ui.optionSelectFeaturesRectangle.isChecked():
                mapToolKey = MapTools.SelectFeature
            elif self.ui.optionSelectFeaturesPolygon.isChecked():
                mapToolKey = MapTools.SelectFeatureByPolygon
            elif self.ui.optionSelectFeaturesFreehand.isChecked():
                mapToolKey = MapTools.SelectFeatureByFreehand
            elif self.ui.optionSelectFeaturesRadius.isChecked():
                mapToolKey = MapTools.SelectFeatureByRadius
            self.ui.mActionSelectFeatures.setChecked(True)
        else:
            self.ui.mActionSelectFeatures.setChecked(False)

        self.ui.mMapWidget.setMapTool(mapToolKey, *args)

    def setMapsPerMapView(self, cols: int, rows: int):
        """
        Sets the number of map canvases that is shown per map view
        :type cols: int
        :type rows: int
        """
        self.mapWidget().setMapsPerMapView(cols, rows)

    def setMapSize(self, size: QSize):
        """
        Sets the MapCanvas size.
        :param size: QSize
        """
        self.mapWidget().setMapSize(size)

    def setCrs(self, crs: QgsCoordinateReferenceSystem):
        self.mapWidget().setCrs(crs)

    def setSpatialExtent(self, *args):
        """
        Sets the map canvas extent
        :param spatialExtent: SpatialExtent
        """
        self.mapWidget().setSpatialExtent(*args)

    def setSpatialCenter(self, *args):
        """
        Sets the center of map canvases
        :param spatialPoint: SpatialPoint
        """
        self.mapWidget().setSpatialCenter(*args)

    def spatialExtent(self) -> SpatialExtent:
        """
        Returns the map extent
        :return: SpatialExtent
        """
        return self.mapWidget().spatialExtent()

    def spatialCenter(self) -> SpatialPoint:
        """
        Returns the map center
        :return: SpatialPoint
        """
        return self.mapWidget().spatialCenter()

    def setCurrentLocation(self, spatialPoint: SpatialPoint, mapCanvas: QgsMapCanvas = None):
        """
        Sets the current "last selected" location, for which different properties might get derived,
        like cursor location values and SpectraProfiles.
        :param spatialPoint: SpatialPoint
        :param mapCanvas: QgsMapCanvas (optional), the canvas on which the location got selected
        """
        if not isinstance(spatialPoint, SpatialPoint):
            raise TypeError(f'Expected spatialPoint to be SpatialPoint, got {type(spatialPoint).__name__}')

        try:
            bCLV = self.ui.optionIdentifyCursorLocation.isChecked()
            bSP = self.ui.optionIdentifySpectralProfile.isChecked()
            bTP = self.ui.optionIdentifyTemporalProfile.isChecked()
            bCenter = self.ui.optionMoveCenter.isChecked()

            self.mCurrentMapLocation = spatialPoint

            if isinstance(mapCanvas, QgsMapCanvas):
                self.sigCurrentLocationChanged[QgsCoordinateReferenceSystem, QgsPointXY, QgsMapCanvas].emit(
                    self.mCurrentMapLocation.crs(), self.mCurrentMapLocation, mapCanvas)

                if bCLV:
                    self.loadCursorLocationValueInfo(spatialPoint, mapCanvas)

                if bCenter:
                    mapCanvas.setCenter(spatialPoint.toCrs(mapCanvas.mapSettings().destinationCrs()))

                if bSP:
                    self.loadCurrentSpectralProfile(spatialPoint, mapCanvas)

            if bTP:
                self.loadCurrentTemporalProfile(spatialPoint)
        except Exception as ex:
            logger.debug(str(ex))

        self.sigCurrentLocationChanged[QgsCoordinateReferenceSystem, QgsPointXY].emit(
            self.mCurrentMapLocation.crs(),
            self.mCurrentMapLocation)

    @pyqtSlot(SpatialPoint, QgsMapCanvas)
    def loadCursorLocationValueInfo(self, spatialPoint: SpatialPoint, mapCanvas: QgsMapCanvas):
        self.ui.dockCursorLocation.loadCursorLocation(spatialPoint, mapCanvas)

    @pyqtSlot(SpatialPoint, QgsMapCanvas)
    def loadCurrentSpectralProfile(
        self, spatialPoint: SpatialPoint, mapCanvas: QgsMapCanvas
    ) -> List[Tuple[Dict, QgsExpressionContext]]:
        """
        Loads SpectralProfiles from a location defined by `spatialPoint`
        :param spatialPoint: SpatialPoint
        :param mapCanvas: QgsMapCanvas
        """
        if self.mCurrentMapSpectraLoading not in ['TOP', 'ALL']:
            raise ValueError('Unknown map spectra loading mode')
        if not isinstance(spatialPoint, SpatialPoint):
            raise TypeError(f'Expected spatialPoint to be SpatialPoint, got {type(spatialPoint).__name__}')
        from .mapcanvas import MapCanvas
        if not isinstance(mapCanvas, MapCanvas):
            raise TypeError(f'Expected mapCanvas to be MapCanvas, got {type(mapCanvas).__name__}')
        # tsd: TimeSeriesDate = mapCanvas.tsd()

        sensorLayers = [lyr for lyr in mapCanvas.layers() if has_sensor_id(lyr)]

        profilesAndContext = []

        for lyr in sensorLayers:

            pt2 = spatialPoint.toCrs(lyr.crs())
            if isinstance(pt2, SpatialPoint):
                if not lyr.extent().contains(pt2):
                    continue
            source = StandardLayerProfileSource(lyr)
            results = source.collectProfiles(spatialPoint, kernel_size=QSize(1, 1), snap=False)

            if len(results) > 0:
                profilesAndContext.extend(results)

            if self.mCurrentMapSpectraLoading == 'TOP':
                break

        self.setCurrentSpectralProfiles(profilesAndContext)

        return profilesAndContext

    def setCurrentSpectralProfiles(self, spectra: List[Tuple[Dict, QgsExpressionContext]]):

        speclibs = self.spectralLibraries()
        speclib = None
        if is_spectral_library(self.currentLayer()):
            speclib = self.currentLayer()
        else:
            for sl in speclibs:
                if sl.dataProvider().name() == 'memory':
                    speclib = sl
                    break

        if speclib is None:
            # create in-memory speclib and show
            speclib = self.createSpectralLibrary()

        if not is_spectral_library(speclib):
            raise ValueError('Expected a spectral library')
        # dock = self.showSpectralLibraryDock(speclib)
        self.showSpectralLibraryDock(speclib)

        pfields = profile_field_list(speclib)
        CANDIDATES = dict()
        if len(pfields) > 0:

            feature_list: List[QgsFeature] = []
            pfield: QgsField = pfields[0]
            fid = 0
            g: Optional[QgsGeometry] = None
            for (profileDict, context) in spectra:
                fid += 1
                feature = QgsFeature(speclib.fields())
                feature.setId(fid)

                # set spectral profile values
                dump = encodeProfileValueDict(profileDict, encoding=pfield)
                feature.setAttribute(pfield.name(), dump)

                if g is None and context.hasGeometry():
                    # use the geometry related to the origin of the 1. profile field as
                    # feature geometry
                    _g = QgsGeometry(context.geometry())
                    crs = context.variable('_source_crs')
                    if speclib.crs().isValid() and isinstance(crs, QgsCoordinateReferenceSystem) and crs.isValid():
                        trans = QgsCoordinateTransform()
                        trans.setSourceCrs(crs)
                        trans.setDestinationCrs(speclib.crs())
                        if _g.transform(trans) == Qgis.GeometryOperationResult.Success:
                            g = _g

                    del crs
                if isinstance(g, QgsGeometry):
                    feature.setGeometry(QgsGeometry(g))

                varnames = [n for n in speclib.fields().names() if n in n in context.variableNames()]
                for n in varnames:
                    vfield: QgsField = speclib.fields()[n]

                    try:
                        newValue = vfield.convertCompatible(context.variable(n))
                        feature.setAttribute(n, newValue)
                    except ValueError as ex:
                        print(ex, file=sys.stderr)
                feature_list.append(feature)
            CANDIDATES[speclib.id()] = feature_list

        for dw in self.spectralLibraryDockWidgets():
            current_profiles = dict()
            speclib_ids = [sl.id() for sl in dw.spectralLibraries()]
            for lid in list(CANDIDATES.keys()):
                if lid in speclib_ids:
                    current_profiles[lid] = CANDIDATES.pop(lid)

            dw.SLW.plotModel().addProfileCandidates(current_profiles)

            if len(CANDIDATES) == 0:
                break

    @pyqtSlot(SpatialPoint)
    def loadCurrentTemporalProfile(self, spatialPoint: SpatialPoint):

        existing = self.profileDock.mVis.layerFields()
        if len(existing) == 0:
            # ensure that we have a temporal profile layer instance
            self.initTemporalProfileLayer()
            self.profileDock.mVis.createVisualization()

        layer = fieldname = None
        for (lyr, fn) in self.profileDock.mVis.layerFields():
            layer = lyr
            fieldname = fn
            break

        if isinstance(layer, QgsVectorLayer) and isinstance(fieldname, str):
            self.profileDock.loadTemporalProfile(spatialPoint, layer=layer, field=fieldname)
        else:
            self.logMessage('Cannot load temporal profile: target layer undefined', LOG_MESSAGE_TAG,
                            Qgis.MessageLevel.Warning)

    def initTemporalProfileLayer(self) -> Optional[QgsVectorLayer]:
        """
        Create a new temporal profile layer if none exists in the project.
        Returns the 1st temporal profile memory layer found in the EOTSV project.
        """
        has_tl_lyr = False
        for lid, lyr in self.project().mapLayers().items():
            if TemporalProfileUtils.isProfileLayer(lyr) and lyr.dataProvider().name() == 'memory':
                self.mTemporalProfileLayerInitialized = True
                return lyr
        if not has_tl_lyr:
            lyr = self.createTemporalProfileLayer(skip_dialog=True)
            if isinstance(lyr, QgsVectorLayer):
                lyr.setName('Temporal Profiles')
                with edit(lyr):
                    lyr.addAttribute(QgsField('notes', QMetaType.Type.QString))
                # self.addMapLayers([lyr])
                self.mTemporalProfileLayerInitialized = True
                return lyr
        self.mTemporalProfileLayerInitialized = False
        return None

    def messageBar(self) -> QgsMessageBar:
        """
        Returns the QgsMessageBar that is used to show messages in the TimeSeriesViewer UI.
        :return: QgsMessageBar
        """
        return self.ui.mMapWidget.messageBar()

    def loadTimeSeriesDefinition(self,
                                 file: Union[None, str, Path] = None,
                                 n_max: int = None,
                                 runAsync: bool = True):
        """
        Loads a time series definition file
        :param file:
        :param n_max:
        :return:
        """
        if file:
            file = Path(file)

        if file is None:

            settings = EOTSVSettingsManager.settings()
            defPath = settings.timeSeriesDefinitionFile
            defDir = None
            if isinstance(defPath, Path):
                defDir = str(defPath.parent)

            filters = "JSON (*.json);;" + \
                      "CSV (*.csv *.txt);;" + \
                      "All files (*.*)"

            file, filter = QFileDialog.getOpenFileName(caption='Load Time Series definition', directory=defDir,
                                                       filter=filters)

        if file not in [None, '']:
            file = Path(file)
            if file.is_file():
                self.mTimeSeriesDefinitionFile = file
            self.mTimeSeries.loadFromFile(file, n_max=n_max, runAsync=runAsync)

    def currentMapCanvas(self) -> MapCanvas:
        return self.mapWidget().currentMapCanvas()

    def currentLayer(self) -> QgsMapLayer:
        """
        Returns the current layer of the active (last clicked) map view
        :return: QgsMapLayer
        """
        return self.mapWidget().currentLayer()

    def layerTreeView(self) -> Optional[QgsLayerTreeView]:
        for mv in self.mapViews():
            return mv.layerTreeView()

        return None

    def createMapView(self, *args, **kwds) -> MapView:
        """
        Creates a new MapView.
        :return: MapView
        """
        return self.mapWidget().createMapView(*args, **kwds)

    def mapViews(self) -> List[MapView]:
        """
        Returns all MapViews
        :return: [list-of-MapViews]
        """
        return self.mapWidget().mapViews()

    def icon(self) -> QIcon:
        """
        Returns the EO Time Series Viewer icon
        :return: QIcon
        """
        import eotimeseriesviewer
        return eotimeseriesviewer.icon()

    def temporalProfileDock(self) -> TemporalProfileDock:
        return self.profileDock

    def temporalProfiles(self) -> list:
        """
        Returns collected temporal profiles
        :return: [list-of-TemporalProfiles]
        """
        return self.profileDock.temporalProfileLayer()[:]

    def logMessage(self, message: str, tag: str, level):
        """

        """
        if level == Qgis.MessageLevel.Critical:
            duration = 200
        else:
            duration = 50
        if tag == LOG_MESSAGE_TAG and level in [Qgis.MessageLevel.Critical, Qgis.MessageLevel.Warning]:
            lines = message.splitlines()
            self.messageBar().pushMessage(tag, lines[0], message, level, duration)

    def onSensorAdded(self, sensor: SensorInstrument):
        sensor.sigNameChanged.connect(lambda *args, s=sensor: self.onSensorNameChanged(sensor))

        knownName = EOTSVSettingsManager.sensorName(sensor)
        if isinstance(knownName, str) and len(knownName) > 0:
            sensor.setName(knownName)
        else:
            self.onSensorNameChanged(sensor)  # save the sensor name to the settings

    def onSensorNameChanged(self, sensor: SensorInstrument):
        # save changed names to settings

        if sensor in self.sensors():
            EOTSVSettingsManager.saveSensorName(sensor)

    def onTimeSeriesChanged(self, *args):
        if not self.mSpatialMapExtentInitialized:
            if len(self.mTimeSeries) > 0:
                extent = self.timeSeries().maxSpatialExtent()
                if isinstance(extent, SpatialExtent):
                    logger.debug(f'Extent changed to {extent}')
                    self.mapWidget().setCrs(extent.crs())
                    self.mapWidget().setSpatialExtent(extent)
                    self.mSpatialMapExtentInitialized = True
                else:
                    self.mSpatialMapExtentInitialized = False
                    logger.debug('Failed to calculate max. spatial extent of TimeSeries with length {}'.format(
                        len(self.timeSeries())))
                lastDate = self.ui.mMapWidget.currentDate()
                if lastDate:
                    tsd = self.timeSeries().findDate(lastDate)
                else:
                    tsd = self.timeSeries()[0]
                self.setCurrentDate(tsd, show_if_hidden=False)

                if len(self.mapViews()) == 0:
                    self.createMapView()

        self.mSpatialMapExtentInitialized = len(self.mTimeSeries) > 0

    def mapWidget(self) -> MapWidget:
        """
        Returns the MapWidget that contains all map canvases.
        :return: MapWidget
        """
        return self.ui.mMapWidget

    def saveTimeSeriesDefinition(self, path: Union[None, str, Path] = None):
        if path is None:
            settings = EOTSVSettingsManager.settings()
            defFile = str(settings.timeSeriesDefinitionFile)

            filters = "JSON (*.json);;" + \
                      "CSV (*.csv *.txt);;" + \
                      "All files (*.*)"
            path, filter = QFileDialog.getSaveFileName(caption='Save Time Series definition', filter=filters,
                                                       directory=defFile)

        if path not in [None, '']:
            path = self.mTimeSeries.saveToFile(path)
            settings = EOTSVSettingsManager.settings()
            settings.timeSeriesDefinitionFile = Path(path)
            EOTSVSettingsManager.saveSettings(settings)

    def loadFORCEProducts(self, *args, force_cube=None, tile_ids: str = None):

        settings = EOTSVSettingsManager.settings()

        d = FORCEProductImportDialog(parent=self.ui)
        if force_cube is None:
            force_cube = settings.forceRootDir
        if force_cube:
            d.setRootFolder(force_cube)

        if force_product := settings.forceProduct:
            d.setProductType(force_product)

        if tile_ids:
            d.setTileIDs(str(tile_ids))

        if d.exec() == QDialog.DialogCode.Accepted:
            settings = EOTSVSettingsManager.settings()

            settings.forceRootDir = Path(d.rootFolder())
            settings.forceProduct = d.productType()
            EOTSVSettingsManager.saveSettings(settings)

            search_results = d.files()
            if not isinstance(search_results, list):
                task = FindFORCEProductsTask(d.productType(), d.rootFolder(),
                                             tile_ids=d.tileIds(),
                                             dateMin=d.minDate(), dateMax=d.maxDate())

                def onCompleted(t: FindFORCEProductsTask):
                    files = t.files()
                    self.addTimeSeriesImages(files)
                    # s = ""

                task.taskCompleted.connect(lambda *args, t=task: onCompleted(task))
                self.taskManager().addTask(task)
            else:
                self.addTimeSeriesImages(search_results)

    def loadTimeSeriesStack(self):

        from eotimeseriesviewer.stackedbandinput import StackedBandInputDialog

        d = StackedBandInputDialog(parent=self.ui)
        if d.exec() == QDialog.DialogCode.Accepted:
            writtenFiles = d.saveImages()
            self.addTimeSeriesImages(writtenFiles)

    def loadExampleTimeSeries(self,
                              n: int = None,
                              loadAsync: bool = True,
                              filter_raster: Union[str, Pattern, Match] = re.compile(r'.*\.tif$'),
                              filter_vector: Union[str, Pattern, Match] = re.compile(r'.*\.(gpkg|geojson)$')):
        """
        Loads an example time series
        :param filter_vector:
        :param filter_raster:
        :param loadAsync: object
        :param n: int, max. number of images to load. Useful for developer test-cases
        """

        import example.Images
        exampleDataDir = Path(example.Images.__file__).parent
        rasterFiles = sorted(list(file_search(exampleDataDir, filter_raster, recursive=True)))
        vectorFiles = sorted(list(file_search(exampleDataDir.parent, filter_vector, recursive=True)))

        if isinstance(n, bool) or not isinstance(n, int):
            n = len(rasterFiles)

        # ensure valid inputs for n
        n = min(n, len(rasterFiles))
        n = max(1, n)

        self.addTimeSeriesImages(rasterFiles[0:n], loadAsync=loadAsync)

        if len(self.mapViews()) == 0:
            self.createMapView()

        if len(vectorFiles) > 0:

            # make polygons transparent

            added_vector_layers = self.addVectorData(vectorFiles)

            for lyr in added_vector_layers:
                if isinstance(lyr, QgsVectorLayer):
                    renderer = lyr.renderer()
                    if lyr.geometryType() == QgsWkbTypes.GeometryType.PolygonGeometry and isinstance(
                        renderer, QgsSingleSymbolRenderer
                    ):
                        renderer = renderer.clone()
                        symbol = renderer.symbol()
                        if isinstance(symbol, QgsFillSymbol):
                            symbol.setOpacity(0.25)
                        lyr.setRenderer(renderer)
                    # s = ""
        if not loadAsync:
            self.mapWidget().timedRefresh(load_async=False)

    def timeSeries(self) -> TimeSeries:
        """
        Returns the TimeSeries instance.
        :return: TimeSeries
        """
        return self.mTimeSeries

    def unload(self):
        """Removes the plugin menu item and icon """
        self.iface.removeToolBarIcon(self.action)

    def flashFeatures(self, layer: QgsVectorLayer, featuresIDs: List[int]):

        for c in self.mapCanvases():
            c.flashFeatureIds(layer, featuresIDs)

    def focusTimeSeriesDateVisibility(self, *args, extent: SpatialExtent = None, date: TimeSeriesDate = None):
        """
        Adjusts the visibility of TimeSeriesDates to the presence of data in a spatial extent.
        :param args:
        :type args:
        :param extent:
        :type extent:
        :param date:
        :type date:
        :return:
        :rtype:
        """

        if extent is None:
            extent = self.mapWidget().spatialExtent()

        if date is None:
            date = self.mapWidget().currentDate()

        self.timeSeries().focusVisibility(extent, date_of_interest=date)

    def registerMapLayerConfigWidgetFactory(self, factory: QgsMapLayerConfigWidgetFactory):
        self.ui.dockLayerStyling.registerMapLayerConfigWidgetFactory(factory)

    def unregisterMapLayerConfigWidgetFactory(self, factory: QgsMapLayerConfigWidgetFactory):
        self.ui.dockLayerStyling.unregisterMapLayerConfigWidgetFactory(factory)

    def _syncLayerStyling(self):
        # A sensor tree node can resolve to a different raster in each canvas.
        self.ui.dockLayerStyling.setMapLayer(self.currentLayer(), self.mapWidget().currentMapCanvas())

    def updateCurrentLayerActions(self, *args):
        """
        Enables/disables actions and buttons that relate to the current layer and its current state
        """

        layer = self.currentLayer()
        isVector = isinstance(layer, QgsVectorLayer)
        hasSelectedFeatures = False
        for mv in self.mapViews():
            for view_layer in mv.layers():
                if isinstance(view_layer, QgsVectorLayer) and view_layer.selectedFeatureCount() > 0:
                    hasSelectedFeatures = True
                    break

        self.ui.mActionDeselectFeatures.setEnabled(hasSelectedFeatures)
        self.ui.mActionSelectFeatures.setEnabled(isVector)

        self.ui.mActionToggleEditing.setEnabled(isVector)
        self.ui.mActionToggleEditing.setChecked(isVector and layer.isEditable())

        self.ui.mActionAddFeature.setEnabled(isVector and layer.isEditable())

        if isVector:
            if layer.geometryType() == QgsWkbTypes.GeometryType.PointGeometry:
                icon = QIcon(':/images/themes/default/mActionCapturePoint.svg')
            elif layer.geometryType() == QgsWkbTypes.GeometryType.LineGeometry:
                icon = QIcon(':/images/themes/default/mActionCaptureLine.svg')
            elif layer.geometryType() == QgsWkbTypes.GeometryType.PolygonGeometry:
                icon = QIcon(':/images/themes/default/mActionCapturePolygon.svg')
            else:
                icon = QIcon(':/images/themes/default/mActionCapturePolygon.svg')
            self.ui.mActionAddFeature.setIcon(icon)

        self.ui.mActionSaveEdits.setEnabled(isVector and layer.isEditable())

        if isinstance(layer, (QgsRasterLayer, QgsVectorLayer)):
            self.currentLayerChanged.emit(layer)

    def vectorLayerTools(self) -> EOTSVVectorLayerTools:
        return self.mVectorLayerTools

    def show(self):
        self.ui.show()

    def showAttributeTables(self, layers: List[QgsMapLayer]):
        for lyr in layers:
            if isinstance(lyr, QgsVectorLayer):
                self.showAttributeTable(lyr)

    def showSpectralLibraryDock(self, layer: QgsVectorLayer) -> SpectralLibraryDockWidget:

        # 1. show the dock that already contains the layer

        docks = self.spectralLibraryDockWidgets()
        for dw in docks:
            if layer in dw.spectralLibraries():
                dw.show()
                dw.activateWindow()
                return dw

        # add the layer to the 1st dock, if existing
        for dw in docks:
            dw.SLW.addSpeclib(layer)
            return dw

        # create a new dock widget to show the speclib
        dock = SpectralLibraryDockWidget(speclib=layer, project=self.project())
        dock.SLW.setDelegateOpenRequests(True)
        dock.SLW.sigOpenLayerPropertiesRequest.connect(lambda lid: self.onShowLayerProperties(lyr=lid))
        dock.SLW.sigOpenAttributeTableRequest.connect(lambda lid: self.showAttributeTable(lyr=lid))

        self.ui.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
        self.ui.menuPanels.addAction(dock.toggleViewAction())
        dock.closed.connect(lambda *args, d=dock: self.removeDockWidget(d))
        dock.activateWindow()

        return dock

    def showAttributeTable(self,
                           lyr: Union[str, QgsVectorLayer],
                           filterExpression: str = "") -> QgsDockWidget:

        if isinstance(lyr, str):
            lyr = self.project().mapLayer(lyr)

        if not isinstance(lyr, QgsVectorLayer):
            raise TypeError(f'Expected lyr to be QgsVectorLayer, got {type(lyr).__name__}')

        # 1. check if this layer is already opened as dock widgets
        for d in self.attributeTableDockWidgets():
            vl = d.vectorLayer()
            if isinstance(vl, QgsVectorLayer) and vl == lyr:
                d.show()
                d.activateWindow()
                d.raise_()
                return d

        # 2. create dock widget
        dock = LabelDockWidget(lyr)
        dock.mLabelWidget.sigMoveTo[QDateTime].connect(self.setCurrentDate)
        dock.mLabelWidget.sigMoveTo[QDateTime, object].connect(self.moveTo)
        dock.setObjectName(f'LabelDockWidget{id(dock)}')
        dock.setVectorLayerTools(self.vectorLayerTools())

        self.ui.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
        self.ui.menuPanels.addAction(dock.toggleViewAction())
        dock.closed.connect(lambda *args, d=dock: self.removeDockWidget(d))

        # self.ui.tabifyDockWidget(self.ui.dockProfiles, dock)
        dock.activateWindow()
        return dock

    def removeDockWidget(self, dock: QgsDockWidget):

        if dock in self.ui.findChildren(QgsDockWidget):
            self.ui.removeDockWidget(dock)
            self.ui.menuPanels.removeAction(dock.toggleViewAction())
            dock.close()
            dock.setParent(None)
        # s = ""

    def clearLayoutWidgets(self, L):
        if L is not None:
            while L.count():
                w = L.takeAt(0)
                if w.widget():
                    w.widget().deleteLater()
                # if w is not None:
                #    w.widget().deleteLater()
        QApplication.processEvents()

    def addMapLayers(self, layers: List[QgsMapLayer]) -> List[QgsMapLayer]:
        """
        Adds QgsMapLayers
        :param layers:
        :return:
        """
        if isinstance(layers, QgsMapLayer):
            layers = [layers]

        layers = [lyr for lyr in layers if not has_sensor_id(lyr)]
        if len(layers) > 0:
            self.project().addMapLayers(layers)
            for mapView in self.mapViews():
                if not isinstance(mapView, MapView):
                    raise TypeError(f'Expected mapView to be MapView, got {type(mapView).__name__}')
                for lyr in layers:
                    mapView.addLayer(lyr)

                break  # add to first mapview only

        return layers

    def loadTemporalProfilesForPoints(self):

        reg: QgsProcessingRegistry = QgsApplication.processingRegistry()
        alg = reg.createAlgorithmById(f'{EOTSVProcessingProvider.id()}:{ReadTemporalProfiles.name()}')
        if not isinstance(alg, ReadTemporalProfiles):
            raise TypeError(f'Expected alg to be ReadTemporalProfiles, got {type(alg).__name__}')
        # alg = alg.createInstance()

        feedback = QgsProcessingFeedback()
        context = QgsProcessingContext()
        context.setFeedback(feedback)
        context.setProject(self.project())

        layer = None
        d = AlgorithmWidget(alg, context=context, iface=self)

        def onExecuted(success, results):
            nonlocal layer
            if success and alg.OUTPUT in results:
                layer = results.get(alg.OUTPUT)
                if isinstance(layer, str):
                    layer = QgsProcessingUtils.mapLayerFromString(layer, d.processingContext())
            d.close()

        d.algorithmFinished.connect(onExecuted)
        d.exec()

        if isinstance(layer, QgsVectorLayer) and TemporalProfileUtils.isProfileLayer(layer):
            self.addMapLayers([layer])
            return layer
        return None

    def createTemporalProfileLayer(self, skip_dialog: bool = False) -> Optional[QgsVectorLayer]:
        """
        Create a new temporal profile layer
        :return:
        """

        reg: QgsProcessingRegistry = QgsApplication.processingRegistry()
        alg = reg.createAlgorithmById(f'{EOTSVProcessingProvider.id()}:{CreateEmptyTemporalProfileLayer.name()}')
        if not isinstance(alg, CreateEmptyTemporalProfileLayer):
            raise TypeError(f'Expected alg to be CreateEmptyTemporalProfileLayer, got {type(alg).__name__}')
        feedback = QgsProcessingFeedback()
        context = QgsProcessingContext()
        context.setFeedback(feedback)
        context.setProject(self.project())

        layer = None

        if skip_dialog:
            param = {}
            results, success = alg.run(param, context, context.feedback())
            if success:
                layer = QgsProcessingUtils.mapLayerFromString(results[alg.OUTPUT], context)
                # s = ""
        else:
            d = AlgorithmWidget(alg, context=context)

            def onExecuted(success, results):
                nonlocal layer
                if success and alg.OUTPUT in results:
                    lyr = results[alg.OUTPUT]
                    if isinstance(lyr, str):
                        lyr = QgsProcessingUtils.mapLayerFromString(results[alg.OUTPUT], context)

                    layer = lyr
                    # s = ""
                # d.close()

            d.algorithmFinished.connect(onExecuted)
            d.exec()

        if isinstance(layer, QgsVectorLayer) and TemporalProfileUtils.isProfileLayer(layer):
            self.addMapLayers([layer])
            return layer
        return None

    def createSpectralLibrary(self) -> QgsVectorLayer:
        """
        Creates a spectral library and add it to a SpectralLibraryDockWidget
        """
        speclib: QgsVectorLayer = SpectralLibraryUtils.createSpectralLibrary()
        speclib.startEditing()
        for field in SPECTRA_PROFILE_FIELDS:
            speclib.addAttribute(field)
        if not speclib.commitChanges():
            raise RuntimeError('Failed to commit spectral library changes')
        # QgsProject.instance().addMapLayer(speclib)
        self.project().addMapLayer(speclib)
        # w = self.showAttributeTable(speclib)
        self.addMapLayers(speclib)
        return speclib

    def addVectorData(self, files=None) -> List[QgsVectorLayer]:
        """
        Adds vector data
        :param files: vector layer sources
        :return: [list-of-QgsVectorLayers]
        """
        vectorLayers = []
        if files is None:
            settings = EOTSVSettingsManager.settings()
            if settings.dirVectorSources:
                defDir = str(settings.dirVectorSources)
            else:
                defDir = None
            filters = QgsProviderRegistry.instance().fileVectorFilters()
            files, filter = QFileDialog.getOpenFileNames(directory=defDir, filter=filters)

            if len(files) > 0 and os.path.exists(files[0]):
                dn = os.path.dirname(files[0])
                settings.dirVectorSources = Path(dn)

        if not isinstance(files, list):
            files = [files]
        if files:
            # As in QGIS Desktop, create the geometry's default renderer before
            # loading any partial QML style (e.g. a file containing only forms).
            options = QgsProviderSublayerDetails.LayerOptions(self.project().transformContext())
            options.loadDefaultStyle = False
            for f in files:
                for layer in subLayers(f, options=options):
                    if layer is not None and layer.isValid():
                        layer.loadDefaultStyle()
                        vectorLayers.append(layer)

            if len(vectorLayers) > 0:
                self.addMapLayers(vectorLayers)

        return vectorLayers

    def addTimeSeriesImages(self, image_sources: Optional[list], loadAsync: bool = True):
        """
        Adds images to the time series
        :param image_sources:
        """
        if image_sources is None:
            settings = EOTSVSettingsManager.settings()
            defDir = settings.dirRasterSources
            if defDir:
                defDir = str(defDir)

            filters = QgsProviderRegistry.instance().fileRasterFilters()

            image_sources, filter = QFileDialog.getOpenFileNames(
                directory=defDir,
                filter=filters,
                parent=self.ui,
                # options=QFileDialog.DontUseNativeDialog #none-native is too slow
            )

            if len(image_sources) > 0 and os.path.exists(image_sources[0]):
                dn = os.path.dirname(image_sources[0])
                settings.dirRasterSources = Path(dn)
                EOTSVSettingsManager.saveSettings(settings)

        if image_sources:
            self.mTimeSeries.addSourceInputs(image_sources, runAsync=loadAsync)

    def clearTimeSeries(self):

        # self.mTimeSeries.beginResetModel()
        self.mTimeSeries.clear()
        # self.mTimeSeries.endResetModel()


class SaveAllMapsDialog(QDialog):

    def __init__(self, parent=None):
        super(SaveAllMapsDialog, self).__init__(parent)
        loadUi(DIR_UI / 'saveallmapsdialog.ui', self)
        self.setWindowTitle('Save Maps')
        if not isinstance(self.fileWidget, QgsFileWidget):
            raise TypeError('Expected self.fileWidget to be QgsFileWidget')
        if not isinstance(self.cbFileType, QComboBox):
            raise TypeError('Expected self.cbFileType to be QComboBox')

        self.fileWidget.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)

        formats = [('Portable Network Graphics (*.png)', 'PNG'),
                   ('Joint Photographic Experts Group (*.jpg)', 'JPG'),
                   ('Windows Bitmap (*.bmp)', 'BMP'),
                   ('Portable Bitmap (*.pbm)', 'PBM'),
                   ('Portable Graymap (*.pgm)', 'PGM'),
                   ('Portable Pixmap (*.ppm)', 'PPM'),
                   ('X11 Bitmap (*.xbm)', 'XBM'),
                   ('X11 Pixmap (*.xpm)', 'XPM'),
                   ]

        for t in formats:
            self.cbFileType.addItem(t[0], userData=t[1])

        self.fileWidget.fileChanged.connect(self.validate)

        self.buttonBox.button(QDialogButtonBox.StandardButton.Save).clicked.connect(
            lambda: self.setResult(QDialog.DialogCode.Accepted))
        self.buttonBox.button(QDialogButtonBox.StandardButton.Cancel).clicked.connect(
            lambda: self.setResult(QDialog.DialogCode.Rejected))
        self.validate()

    def validate(self, *args):
        b = os.path.isdir(self.directory())
        self.buttonBox.button(QDialogButtonBox.StandardButton.Save).setEnabled(b)

    def setDirectory(self, path: str):
        if not os.path.isdir(path):
            raise NotADirectoryError(path)
        self.fileWidget.setFilePath(path)

    def directory(self) -> str:
        """
        Returns the selected directory
        :return: str
        """
        return self.fileWidget.filePath()

    def fileType(self) -> str:
        """
        Returns the selected file type
        :return:
        """
        return self.cbFileType.currentData(Qt.ItemDataRole.UserRole)


def disconnect_signal(signal):
    while True:
        try:
            signal.disconnect()
        except TypeError:
            break
