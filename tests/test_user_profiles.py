import unittest

import numpy as np
from pyqtgraph import mkPen, PlotDataItem

from eotimeseriesviewer import DIR_REPO
from eotimeseriesviewer import initAll
from eotimeseriesviewer.dateparser import ImageDateUtils
from eotimeseriesviewer.derivedplotdataitems.dpdicontroller import DPDIController, DPDIControllerSettingsDialog, \
    DPDIControllerModel
from eotimeseriesviewer.main import EOTimeSeriesViewer
from eotimeseriesviewer.temporalprofile.datetimeplot import DateTimePlotDataItem, DateTimePlotWidget
from eotimeseriesviewer.tests import start_app, TestCase, TestObjects
from qgis.PyQt.QtWidgets import QDialog

start_app()
initAll()


class UserFunctionTests(TestCase):

    def test_DateTimeDerivationDataItem(self):
        path_ufunc_example = DIR_REPO / 'eotimeseriesviewer/temporalprofile/userfunctions/user_function_example.py'
        self.assertTrue(path_ufunc_example.is_file())
        with open(path_ufunc_example, 'r') as f:
            code = f.read()
        code_obj = compile(code, path_ufunc_example.name, 'exec')
        dates, ndvi_values = TestObjects.generate_seasonal_ndvi_dates()
        x = np.asarray([ImageDateUtils.timestamp(d) for d in dates])

        pdi1 = DateTimePlotDataItem(x=x, y=ndvi_values, pen=mkPen('white'), name='Profile A')
        pdi2 = DateTimePlotDataItem(x=x + 0.5, y=ndvi_values * 0.5, pen=mkPen('white'), name='Profile B')
        pdi2.setSelected(True)
        w = DateTimePlotWidget()

        controller = DPDIController(w.plotItem)
        controller.setFunction(code_obj)

        w.plotItem.addItem(pdi1)
        w.plotItem.mPlotDataControllerModel.addController(controller)
        w.plotItem.addItem(pdi2)
        w.plotItem.updateDerivedItems()

        self.showGui(w)

    @unittest.skipIf(TestCase.runsInCI(), 'GUI testing only')
    def test_in_eotsv(self):
        eotsv = EOTimeSeriesViewer()
        eotsv.loadExampleTimeSeries(loadAsync=False)
        eotsv.activateIdentifyTemporalProfileMapTool()
        eotsv.loadCurrentTemporalProfile(eotsv.spatialCenter())
        self.showGui(eotsv.ui)

    def test_controller_model(self):

        dates, ndvi_values = TestObjects.generate_seasonal_ndvi_dates()
        x = np.asarray([ImageDateUtils.timestamp(d) for d in dates])

        pdi1 = DateTimePlotDataItem(x=x, y=ndvi_values, pen=mkPen('white'), name='Profile A')
        w = DateTimePlotWidget()

        pi = w.plotItem
        model = pi.mPlotDataControllerModel
        self.assertIsInstance(model, DPDIControllerModel)

        example_folder = DIR_REPO / 'eotimeseriesviewer/temporalprofile/userfunctions'
        model.setExampleFolder(example_folder)

        c = DPDIController()

        c.setName('My controller')
        code = """
import numpy as np

coefficients = np.polyfit(x, y, deg=1)
y2 = np.polyval(coefficients, x)
results = {'y':y2, 'x':x, 'pen': 'red', 'name':'linear'}"""

        self.assertTrue(c.setFunction(code), c.error())

        model.addController(c)

        pi.addItem(pdi1)
        items = list(pi.dateTimePlotDataItems())
        derivedItems = model.createDerivedItems(items)

        self.assertGreater(len(derivedItems), 0)
        for i in derivedItems:
            self.assertIsInstance(i, PlotDataItem)

        if not TestCase.runsInCI():
            model.showControllerSettingsDialog()

        self.showGui(w)

    def test_controller_validation(self):
        model = DPDIControllerModel()
        model.setPlotDataItemExample(PlotDataItem(x=np.arange(3, dtype=float), y=np.ones(3)))
        for source, valid in [('results = {"y": y + x}', True),
                              ('results = ', False),
                              ('results = missing_name', False)]:
            with self.subTest(source=source):
                data = {'code': source}
                model.validateControllerSettings(data)
                self.assertEqual(data['success'], valid, data['error'])
                self.assertEqual(data['error'] is None, valid)

    def test_derived_function_dialog(self):

        dates, ndvi_values = TestObjects.generate_seasonal_ndvi_dates()
        x = np.asarray([ImageDateUtils.timestamp(d) for d in dates])

        pdi1 = DateTimePlotDataItem(x=x, y=ndvi_values, pen=mkPen('white'), name='Profile A')
        w = DateTimePlotWidget()

        dpdiModel = w.plotItem.mPlotDataControllerModel
        w.plotItem.addItem(pdi1)
        w.plotItem.updateDerivedItems()

        d = DPDIControllerSettingsDialog(dpdiModel)

        self.assertIsInstance(d.showSelectedOnly(), bool)
        d.updateModel()

        def onControllerChanged():
            print('# update model')
            d.updateModel(dpdiModel)

        d.validationRequest.connect(dpdiModel.validateControllerSettings)
        d.controllerChanged.connect(onControllerChanged)

        udf_folder = DIR_REPO / 'eotimeseriesviewer/temporalprofile/userfunctions'
        d.setExampleFolder(udf_folder)

        w.show()

        if TestCase.runsInCI():
            d.show()
        else:
            if d.exec() == QDialog.DialogCode.Accepted:
                d.updateModel(dpdiModel)

        self.showGui(w)
