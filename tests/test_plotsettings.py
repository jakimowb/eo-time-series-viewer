import gc
import json
import random
import unittest
from unittest.mock import patch
from typing import List

import numpy as np
from pyqtgraph import PlotCurveItem

from eotimeseriesviewer import initResources, spectralindices
from eotimeseriesviewer.dateparser import ImageDateUtils
from eotimeseriesviewer.qgispluginsupport.qps.layerproperties import AttributeTableWidget
from eotimeseriesviewer.qgispluginsupport.qps.plotstyling.plotstyling import PlotStyle
from eotimeseriesviewer.qgispluginsupport.qps.utils import SpatialPoint
from eotimeseriesviewer.qgispluginsupport.qps.vectorlayertools import VectorLayerTools
from eotimeseriesviewer.sensors import SensorInstrument
from eotimeseriesviewer.sensorvisualization import SensorDockUI
from eotimeseriesviewer.temporalprofile.datetimeplot import copyProfiles, DateTimePlotDataItem, DateTimePlotWidget
from eotimeseriesviewer.temporalprofile.plotsettings import PlotSettingsTreeView, PythonCodeItem, TPVisSensor, \
    TPVisSettings
from eotimeseriesviewer.temporalprofile.temporalprofile import TemporalProfileEditorWidgetFactory, TemporalProfileUtils
from eotimeseriesviewer.temporalprofile.visualization import TemporalProfileDock, TemporalProfileVisualization
from eotimeseriesviewer.tests import EOTSVTestCase, start_app, TestObjects
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtGui import QAction, QIcon, QPen, QStandardItemModel, QColor
from qgis.PyQt.QtWidgets import QApplication
from qgis.PyQt.QtWidgets import QHBoxLayout, QMenu, QPushButton, QSplitter, QTreeView, QVBoxLayout, QWidget
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer

start_app()
initResources()

TemporalProfileEditorWidgetFactory.register()


class PlotSettingsTests(EOTSVTestCase):

    def test_TemporalProfileVisualization(self):
        view = PlotSettingsTreeView()
        widget = DateTimePlotWidget()
        sensorDock = SensorDockUI()

        project = QgsProject()
        tpVis = TemporalProfileVisualization(view, widget)
        tpVis.setProject(project)

        ts = TestObjects.createTimeSeries()
        tpVis.setTimeSeries(ts)
        sensorDock.setTimeSeries(ts)

        tpl = TestObjects.createProfileLayer(ts)
        project.addMapLayer(tpl)
        tpl.selectAll()

        btnAddVis = QPushButton('Add Vis')
        btnAddVis.clicked.connect(tpVis.createVisualization)
        btnAddVis.click()
        l0 = QHBoxLayout()
        l0.addWidget(btnAddVis)

        layout = QHBoxLayout()
        layout.addWidget(view)
        layout.addWidget(widget)
        layout.addWidget(sensorDock)

        v = QVBoxLayout()
        v.addLayout(l0)
        v.addLayout(layout)

        w = QWidget()
        w.setLayout(v)
        tpVis.updatePlotIfChanged()
        self.showGui(w)
        ts.clear()

    def assertIsJSONizable(self, value):
        text = json.dumps(value, ensure_ascii=False)
        self.assertIsInstance(text, str)
        value2 = json.loads(text)

        self.assertEqual(value, value2)

    @patch.object(spectralindices, 'has_spyndex', False)
    def test_bandIndexMenu_without_spyndex(self):
        parent = QMenu()
        view = PlotSettingsTreeView()
        menu = view.addSpectralIndexMenu(parent, [PythonCodeItem('Band')])
        message, = menu.actions()
        self.assertFalse(message.isEnabled())
        self.assertIn('spyndex', message.text())
        self.assertIn('pip install spyndex', message.toolTip())

    def test_bandIndexMenu(self):

        m = QMenu()
        item = PythonCodeItem('Band')
        view = PlotSettingsTreeView()
        menu = view.addSpectralIndexMenu(m, [item])

        self.assertIsInstance(menu, QMenu)
        for a in menu.findChildren(QAction):
            a: QAction

            if a.data():
                index = a.data()
                a.trigger()
                self.assertEqual(item.mPythonExpression, index)
            # s = ""
            print(a.text())
        self.showGui(m)

    def test_settings(self):

        settings_item = TPVisSettings()

        action = QAction('My Action')
        action.setObjectName('MyAction')
        action.setChecked(True)
        action.setCheckable(True)
        action.setIcon(QIcon(r':/images/themes/default/mIconLineLayer.svg'))
        action.setToolTip('My Tooltip')

        def onToggled(b):
            print(f'Checked: {b}')

        action.toggled.connect(onToggled)

        settings_item.createActionItem(action)
        model = QStandardItemModel()

        model.insertRow(0, settings_item)

        view = QTreeView()
        view.setModel(model)
        self.showGui(view)

    def test_SensorItems(self):
        ts = TestObjects.createTimeSeries()

        tpSensor = TPVisSensor()
        data = tpSensor.settingsMap()
        self.assertIsInstance(data, dict)
        self.assertIsJSONizable(data)

        for sensor in ts.sensors():
            tpSensor.setSensor(sensor.id())
            data = tpSensor.settingsMap()
            self.assertIsInstance(data, dict)
            data = json.loads(json.dumps(data))
            self.assertEqual(data['sensor_id'], sensor.id())

        ts.clear()

    def test_TemporalProfileDock_pan_zoom(self):

        ts = TestObjects.createTimeSeries()

        lyr = TestObjects.createProfileLayer(ts)

        project = QgsProject()
        project.addMapLayer(lyr)
        dock = TemporalProfileDock()
        dock.setTimeSeries(ts)
        dock.setProject(project)

        # canvas = QgsMapCanvas()

        cntPan = 0
        cntZoom = 0

        def onPan(*args, **kwds):
            nonlocal cntPan
            cntPan += 1

        def onZoom(*args, **kwargs):
            nonlocal cntZoom
            cntZoom += 1

        lyrTools = VectorLayerTools()
        lyrTools.sigPanRequest.connect(onPan)
        lyrTools.sigZoomRequest.connect(onZoom)

        attribute_tables = {}

        def onAttributeTableRequest(layers: List[QgsVectorLayer], **kwds):

            for lyr in layers:
                lid = lyr.id()
                if lid not in attribute_tables:
                    widget = AttributeTableWidget(lyr)
                    attribute_tables[lid] = widget
                widget = attribute_tables[lid]
                widget.show()

        dock.setVectorLayerTools(lyrTools)
        dock.layerAttributeTableRequest.connect(onAttributeTableRequest)
        fids = lyr.allFeatureIds()
        fid = random.choice(fids)  # nosec B311 # Test data, no security impact

        aPan: QAction = dock.actionPanToSelected
        aZoom: QAction = dock.actionZoomToSelected

        self.assertEqual(dock.mVis.layers(), [lyr])

        self.assertFalse(aPan.isEnabled())
        self.assertFalse(aZoom.isEnabled())

        lyr.selectByIds([fid])
        self.assertTrue(dock.mVis.selectLayer(lyr))

        dock.mVis.flushSignals()
        self.assertEqual(lyr.selectedFeatureCount(), 1)
        self.assertEqual(dock.mVis.layers(), [lyr])

        self.assertTrue(aPan.isEnabled())
        self.assertTrue(aZoom.isEnabled())
        # self.showGui(dock)
        dock.mVis.layerFields()
        lyr.removeSelection()
        dock.mVis.flushSignals()
        # self.showGui(dock)

        self.assertFalse(aPan.isEnabled())
        self.assertFalse(aZoom.isEnabled())
        lyr.selectByIds([fid])
        dock.mVis.flushSignals()

        self.assertTrue(aPan.isEnabled())
        self.assertTrue(aZoom.isEnabled())

        aPan.trigger()
        self.assertEqual(cntPan, 1)
        aZoom.trigger()
        self.assertEqual(cntZoom, 1)

        ts.clear()
        project.removeAllMapLayers()

    def test_copy_profiles(self):

        dates, ndvi_values = TestObjects.generate_seasonal_ndvi_dates()
        x = np.asarray([ImageDateUtils.timestamp(d) for d in dates])
        pdi = DateTimePlotDataItem(x=x, y=ndvi_values, name='Profile A')

        pdi2 = DateTimePlotDataItem(x=x + 0.2, y=ndvi_values * 0.8, name='Profile B')

        copyProfiles([pdi, pdi2], 'json')
        md = QgsApplication.instance().clipboard().mimeData()
        data = json.loads(md.text())
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 2)

        if pdi.mTemporalProfile:
            copyProfiles([pdi, pdi2], 'tp_json')
            md = QgsApplication.instance().clipboard().mimeData()
            data = json.loads(md.text())
            self.assertIsInstance(data, list)
            self.assertEqual(len(data), 2)
            for i, d in enumerate(data):
                self.assertTrue(TemporalProfileUtils.isProfileDict(d))

        copyProfiles([pdi, pdi2], 'csv')
        md = QgsApplication.instance().clipboard().mimeData()
        data = md.text()
        self.assertIsInstance(data, str)
        lines = data.splitlines()
        self.assertEqual(lines[0], f'date,{pdi.name()},{pdi2.name()}')

    def test_DateTimePlotItem(self):

        dates, ndvi_values = TestObjects.generate_seasonal_ndvi_dates()
        x = np.asarray([ImageDateUtils.timestamp(d) for d in dates])
        pdi = DateTimePlotDataItem(x=x, y=ndvi_values, name='Profile A')
        pdi2 = DateTimePlotDataItem(x=x + 0.2, y=ndvi_values * 0.8, name='Profile B')

        selStyle = PlotStyle()
        selStyle.setLineWidth(5)
        selStyle.setLineColor('yellow')

        def func_selection(pdi: DateTimePlotDataItem):
            p = QPen(pdi.mDefaultStyle.linePen)
            p.setColor(QColor('yellow'))
            p.setWidth(p.width() + 3)
            pdi.setPen(p)

        pdi.setSelectedStyle(func_selection)
        pdi2.setSelectedStyle(func_selection)

        def onClicked(curve: PlotCurveItem):
            pdi = curve.parentItem()

            if not isinstance(pdi, DateTimePlotDataItem):
                return

        # pdi.setFlag(QGraphicsItem.ItemIsSelectable, True)
        # pdi.curve.setFlag(QGraphicsItem.ItemIsSelectable, True)
        coll = dict()
        coll[pdi] = 'foo'
        coll[pdi2] = 'bar'
        self.assertEqual(coll[pdi], 'foo')
        self.assertEqual(coll[pdi2], 'bar')

        w = DateTimePlotWidget()

        w.addItem(pdi)
        w.addItem(pdi2)

        self.showGui(w)

    # @unittest.skip("Needs to be rewritten / segfaults")
    def test_TemporalProfileDock(self):

        ts = TestObjects.createTimeSeries()

        for i, sensor in enumerate(ts.sensors()):
            sensor: SensorInstrument
            sensor.setName(f'Sensor {i + 1}')

        btn = QPushButton('Add random profile')

        layer = TestObjects.createProfileLayer(ts)
        self.assertIsInstance(layer, QgsVectorLayer)
        self.assertTrue(layer.isValid())
        l2 = TestObjects.createVectorLayer()

        project = QgsProject()
        project.addMapLayers([layer, l2])

        dock = TemporalProfileDock()
        self.assertEqual(dock.project(), QgsProject.instance())

        dock.setTimeSeries(ts)
        dock.setProject(project)
        self.assertEqual(dock.project(), project)
        self.taskManagerProcessEvents()
        dock.mVis.flushSignals()
        gc.collect()
        QApplication.processEvents()

        dock.setMapDateRange(ts[0].dtg(), ts[5].dtg())

        panel = SensorDockUI()
        panel.setTimeSeries(ts)

        dock.mVis.updatePlot()

        atd = AttributeTableWidget(layer)

        def onAddRandomProfile():
            ext = ts.maxSpatialExtent()
            x = random.uniform(ext.xMinimum(), ext.xMaximum())  # nosec B311 # Test data, no security impact
            y = random.uniform(ext.yMinimum(), ext.yMaximum())  # nosec B311 # Test data, no security impact
            pt = SpatialPoint(ext.crs(), x, y)
            dock.loadTemporalProfile(pt, run_async=False)

        def onMoveToDate(date):
            print(f'# Move to date: {date}')

        dock.sigMoveToDate.connect(onMoveToDate)
        btn.clicked.connect(onAddRandomProfile)
        dock.mVis.removeAllLayerConnections()

        # combine dock and panel with a splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(dock)
        splitter.addWidget(panel)

        vl = QVBoxLayout()
        vl.addWidget(btn)
        vl.addWidget(splitter)
        vl.addWidget(atd)
        w = QWidget()
        w.setLayout(vl)
        w.resize(QSize(1200, 800))
        btn.click()

        self.showGui(w)

        project.removeAllMapLayers()
        ts.clear()


if __name__ == "__main__":
    unittest.main(buffer=False)
