#! python3  # noqa: E265

"""
    Plugin settings form integrated into QGIS 'Options' menu.
"""
import enum
from pathlib import Path
from typing import Any, List, Optional

from osgeo import gdal
from qgis.gui import QgsColorButton, QgsFileWidget, QgsFilterLineEdit, QgsOptionsPageWidget, QgsOptionsWidgetFactory
from qgis.PyQt.QtCore import pyqtSignal, QAbstractTableModel, QItemSelection, QItemSelectionModel, QModelIndex, \
    QSortFilterProxyModel, Qt, QUrl
from qgis.PyQt.QtGui import QColor, QDesktopServices, QIcon
# PyQGIS
from qgis.core import QgsApplication

from eotimeseriesviewer.spectralindices import SpectralIndexBandIdentifierModel, SpectralIndexConstantModel, \
    SpectralIndexModel, SpectralIndexProxyModel
from eotimeseriesviewer import __version__, HOMEPAGE, icon, ISSUE_TRACKER, TITLE, spectralindices
from eotimeseriesviewer.dateparser import DateTimePrecision
from eotimeseriesviewer.qgispluginsupport.qps.utils import loadUi
from eotimeseriesviewer.settings.settings import EOTSVSettings, EOTSVSettingsManager
from eotimeseriesviewer.sensors import SensorInstrument, SensorMatching
from eotimeseriesviewer.utils import setFontButtonPreviewBackgroundColor

# standard

path_ui = Path(__file__).parent / "settings.ui"


class EOTSVSettingsWidget(QgsOptionsPageWidget):
    """Settings form embedded into QGIS 'options' menu."""

    configChanged = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        loadUi(path_ui, self)
        # self.log = PlgLogger().log
        self.settingsManager = EOTSVSettingsManager()

        # header
        self.tbTitle.setText(f"{TITLE} - Version {__version__}")

        # customization
        self.btnHelp.setIcon(QIcon(QgsApplication.iconPath("mActionHelpContents.svg")))
        self.btnHelp.pressed.connect(lambda: QDesktopServices.openUrl(QUrl(HOMEPAGE)))

        self.btnReport.setIcon(
            QIcon(QgsApplication.iconPath("console/iconSyntaxErrorConsole.svg"))
        )
        self.btnReport.pressed.connect(lambda: QDesktopServices.openUrl(QUrl(f'{ISSUE_TRACKER}/new')))

        self.btnReset.setIcon(QIcon(QgsApplication.iconPath("mActionUndo.svg")))
        self.btnReset.pressed.connect(self.resetSettings)

        self.cbSensorMatchingPxDims.setToolTip(SensorMatching.tooltip(SensorMatching.PX_DIMS))
        self.cbSensorMatchingWavelength.setToolTip(SensorMatching.tooltip(SensorMatching.WL))
        self.cbSensorMatchingSensorName.setToolTip(SensorMatching.tooltip(SensorMatching.NAME))

        self.mFileWidgetScreenshots.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.mFileWidgetRasterSources.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.mFileWidgetVectorSources.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)

        self.mSensorSpecsModel = SensorSettingsTableModel()
        self.mSensorSpecsProxyModel = QSortFilterProxyModel()
        self.mSensorSpecsProxyModel.setSourceModel(self.mSensorSpecsModel)

        self.tableViewSensorSettings.setModel(self.mSensorSpecsProxyModel)
        sm = self.tableViewSensorSettings.selectionModel()
        if not isinstance(sm, QItemSelectionModel):
            raise TypeError(f'Expected sm to be QItemSelectionModel, got {type(sm).__name__}')
        sm.selectionChanged.connect(self.onSensorSettingsSelectionChanged)

        self.btnDeleteSelectedSensors.setDefaultAction(self.actionDeleteSelectedSensors)
        self.btnReloadSensorSettings.setDefaultAction(self.actionRefreshSensorList)
        self.actionRefreshSensorList.triggered.connect(self.mSensorSpecsModel.reload)

        self.actionDeleteSelectedSensors.triggered.connect(self.onRemoveSelectedSensors)
        self.actionDeleteSelectedSensors.setEnabled(len(sm.selectedRows()) > 0)
        self.mSensorSpecsModel.clear()

        self.mCanvasColorButton: QgsColorButton
        self.mCanvasColorButton.colorChanged.connect(
            lambda c: setFontButtonPreviewBackgroundColor(c, self.mMapTextFormatButton))

        self.labelSpyndex.setText(spectralindices.SPYNDEX_MESSAGE)
        self.labelSpyndex.setVisible(not spectralindices.has_spyndex)
        self.tabWidget.setVisible(spectralindices.has_spyndex)

        self.bandIdentifierModel = SpectralIndexBandIdentifierModel.instance()
        self.tvBandIdentifiers.setModel(self.bandIdentifierModel)

        self.spectralIndexProxyModel = SpectralIndexProxyModel()
        self.spectralIndexModel: SpectralIndexModel = self.spectralIndexProxyModel.sourceModel()
        self.spectralIndexProxyModel.sourceModel().dataChanged.connect(self.updateShortcutsLabel)
        self.spectralIndexProxyModel.setFilterKeyColumn(-1)
        self.tvSpectralIndices.setModel(self.spectralIndexProxyModel)
        self.mSpectralIndexFilter: QgsFilterLineEdit
        self.mSpectralIndexFilter.valueChanged.connect(self.setSpectralIndexFilter)

        self.btnSpectralIndexFilterUseRegEx.toggled.connect(lambda *args: self.setSpectralIndexFilter(None))
        self.btnSpectralIndexFilterCaseSensitive.toggled.connect(lambda *args: self.setSpectralIndexFilter(None))
        self.spectralConstantModel = SpectralIndexConstantModel.instance()
        self.tvSpectralConstants.setModel(self.spectralConstantModel)

        # load previously saved settings
        self.loadSettings()
        self.listWidget.setCurrentRow(0, QItemSelectionModel.SelectionFlag.Select)

    def updateShortcutsLabel(self):
        shortcuts = self.spectralIndexModel.shortcuts()
        if len(shortcuts) == 0:
            info = '<i>None</i>'
        else:
            info = ', '.join(shortcuts)
        self.labelSpectralIndexShortcuts.setText(info)

    def setSpectralIndexFilter(self, filter: Optional[str] = None):

        if filter is None:
            filter = self.mSpectralIndexFilter.text()

        case_sensitive = self.btnSpectralIndexFilterCaseSensitive.isChecked()
        caseSense = Qt.CaseSensitivity.CaseSensitive if case_sensitive else Qt.CaseSensitivity.CaseInsensitive
        self.spectralIndexProxyModel.setFilterCaseSensitivity(caseSense)

        if self.btnSpectralIndexFilterUseRegEx.isChecked():
            self.spectralIndexProxyModel.setFilterRegularExpression(filter)
        else:
            self.spectralIndexProxyModel.setFilterWildcard(filter)

    def onRemoveSelectedSensors(self):

        sm = self.tableViewSensorSettings.selectionModel()
        if not isinstance(sm, QItemSelectionModel):
            raise TypeError(f'Expected sm to be QItemSelectionModel, got {type(sm).__name__}')

        toRemove = []
        for r in sm.selectedRows():
            srcIdx = self.tableViewSensorSettings.model().mapToSource(r)
            sensor = srcIdx.data(role=Qt.ItemDataRole.UserRole)
            if isinstance(sensor, SensorInstrument):
                toRemove.append(sensor)
        if len(toRemove) > 0:
            self.mSensorSpecsModel.removeSensors(toRemove)

    def onSensorSettingsSelectionChanged(self, selected: QItemSelection, deselected: QItemSelection):
        self.actionDeleteSelectedSensors.setEnabled(len(selected) > 0)

    def apply(self):
        """
        Called to permanently apply the settings shown in the options page (e.g. \
        save them to QgsSettings objects). This is usually called when the options \
        dialog is accepted.
        """
        settings = self.settingsManager.settings()

        settings.dirScreenShots = Path(self.mFileWidgetScreenshots.filePath())
        settings.dirScreenShots = Path(self.mFileWidgetRasterSources.filePath())
        settings.dirScreenShots = Path(self.mFileWidgetVectorSources.filePath())

        settings.dateTimePrecision = self.cbDateTimePrecission.currentData()
        settings.restoreProjectSettings = self.cbStartupRestoreSettings.isChecked()

        sensorMatching = SensorMatching.PX_DIMS
        if self.cbSensorMatchingWavelength.isChecked():
            sensorMatching = sensorMatching | SensorMatching.WL
        if self.cbSensorMatchingSensorName.isChecked():
            sensorMatching = sensorMatching | SensorMatching.NAME
        settings.sensorMatching = sensorMatching

        settings.sensorSpecifications = self.mSensorSpecsModel.specs()

        settings.mapSize.setWidth(self.sbMapSizeX.value())
        settings.mapSize.setHeight(self.sbMapSizeY.value())

        settings.mapUpdateInterval = self.sbMapRefreshIntervall.value()
        settings.mapBackgroundColor = self.mCanvasColorButton.color()

        settings.mapTextFormat = self.mMapTextFormatButton.textFormat()

        # others page
        settings.debug = self.cbDebug.isChecked()

        settings.qgsTaskAsync = self.cbAsyncQgsTasks.isChecked()
        settings.qgsTaskFileReadingThreads = self.sbQgsTaskFileReadingThreads.value()
        settings.bandStatsSampleSize = self.sbBandStatsSampleSize.value()
        settings.rasterOverlapSampleSize = self.sbRasterOverlapSampleSize.value()
        settings.profileStyleCurrent = self.btnProfileCurrent.plotStyle()
        settings.profileStyleAdded = self.btnProfileAdded.plotStyle()

        settings.profileStyleTemporal = self.btnProfileTemporal.plotStyle()

        settings.spectralIndexShortcuts = self.spectralIndexModel.shortcuts()

        self.settingsManager.saveSettings(settings)

        self.configChanged.emit()

    def loadSettings(self):
        """Load options from QgsSettings into UI form."""
        settings: EOTSVSettings = self.settingsManager.settings()

        self.mFileWidgetScreenshots.setFilePath(str(settings.dirScreenShots))
        self.mFileWidgetRasterSources.setFilePath(str(settings.dirRasterSources))
        self.mFileWidgetVectorSources.setFilePath(str(settings.dirVectorSources))

        for e in DateTimePrecision:
            if not isinstance(e, enum.Enum):
                raise TypeError(f'Expected e to be enum.Enum, got {type(e).__name__}')
            self.cbDateTimePrecission.addItem(e.name, e)

        i = self.cbDateTimePrecission.findData(settings.dateTimePrecision)
        if i > -1:
            self.cbDateTimePrecission.setCurrentIndex(i)

        self.cbStartupRestoreSettings.setChecked(settings.restoreProjectSettings)

        self.cbSensorMatchingPxDims.setChecked(bool(settings.sensorMatching & SensorMatching.PX_DIMS))
        self.cbSensorMatchingWavelength.setChecked(bool(settings.sensorMatching & SensorMatching.WL))
        self.cbSensorMatchingSensorName.setChecked(bool(settings.sensorMatching & SensorMatching.NAME))

        self.mSensorSpecsModel.setSpecs(settings.sensorSpecifications)

        self.sbMapSizeX.setValue(settings.mapSize.width())
        self.sbMapSizeY.setValue(settings.mapSize.height())
        self.sbMapRefreshIntervall.setValue(settings.mapUpdateInterval)
        self.mCanvasColorButton.setColor(settings.mapBackgroundColor)
        self.mMapTextFormatButton.setTextFormat(settings.mapTextFormat)

        # others page
        self.cbDebug.setChecked(settings.debug)
        self.cbAsyncQgsTasks.setChecked(settings.qgsTaskAsync)
        self.sbQgsTaskFileReadingThreads.setValue(settings.qgsTaskFileReadingThreads)
        self.sbBandStatsSampleSize.setValue(settings.bandStatsSampleSize)
        self.sbRasterOverlapSampleSize.setValue(settings.rasterOverlapSampleSize)
        self.btnProfileCurrent.setPlotStyle(settings.profileStyleCurrent.clone())
        self.btnProfileAdded.setPlotStyle(settings.profileStyleAdded.clone())

        self.btnProfileTemporal.setPlotStyle(settings.profileStyleTemporal.clone())

        self.spectralIndexModel.setShortcuts(settings.spectralIndexShortcuts)
        self.updateShortcutsLabel()

    def resetSettings(self):
        """Reset settings to default values"""
        default_settings = EOTSVSettings()

        # dump default settings into QgsSettings
        self.settingsManager.saveSettings(default_settings)

        # update the form
        self.loadSettings()
        self.configChanged.emit()


class EOTSVSettingsWidgetFactory(QgsOptionsWidgetFactory):
    """Factory for options widget."""

    configChanged = pyqtSignal()
    _INSTANCE = None

    defaultObjectName = 'mOptionsPageEOTimeSeriesViewerSettings'

    @staticmethod
    def instance() -> 'EOTSVSettingsWidgetFactory':
        if EOTSVSettingsWidgetFactory._INSTANCE is None:
            EOTSVSettingsWidgetFactory._INSTANCE = EOTSVSettingsWidgetFactory()
        return EOTSVSettingsWidgetFactory._INSTANCE

    def __init__(self):
        """Constructor."""
        super().__init__()

    def icon(self) -> QIcon:
        """Returns plugin icon, used to as tab icon in QGIS options tab widget.

        :return: _description_
        :rtype: QIcon
        """
        return icon()

    def createWidget(self, parent) -> EOTSVSettingsWidget:
        """Create settings widget.

        :param parent: Qt parent where to include the options page.
        :type parent: QObject

        :return: options page for tab widget
        :rtype: ConfigOptionsPage
        """
        page = EOTSVSettingsWidget(parent)
        page.setObjectName(self.defaultObjectName)
        page.configChanged.connect(self.configChanged.emit)
        return page

    def title(self) -> str:
        """Returns plugin title, used to name the tab in QGIS options tab widget.

        :return: plugin title from about module
        :rtype: str
        """
        return TITLE

    def helpId(self) -> str:
        """Returns plugin help URL.

        :return: plugin homepage url from about module
        :rtype: str
        """
        return HOMEPAGE


class SensorSettingsTableModel(QAbstractTableModel):
    """
    A table to visualize sensor-specific settings
    """

    def __init__(self):
        super(SensorSettingsTableModel, self).__init__()

        self.mSensors = []
        self.mCNKey = 'Specification'
        self.mCNName = 'Name'
        self.loadSettings()

    def clear(self):
        """Removes all entries"""
        self.removeRows(0, self.rowCount())
        if self.mSensors:
            raise RuntimeError('Expected an empty sensor list')

    def reload(self):
        """
        Reloads the entire table
        :return:
        """
        self.clear()
        self.loadSettings()

    def removeRows(self, row: int, count: int, parent: QModelIndex = QModelIndex()) -> bool:

        if count > 0:
            self.beginRemoveRows(parent, row, row + count - 1)

            for i in reversed(range(row, row + count)):
                del self.mSensors[i]

            self.endRemoveRows()

    def loadSettings(self):
        sensorSpecs = EOTSVSettingsManager.settings().sensorSpecifications

        sensors = []
        for sid, specs in sensorSpecs.items():
            sensor = SensorInstrument(sid)
            sensor.setName(specs['name'])
            sensors.append(sensor)
        self.addSensors(sensors)

    def removeSensors(self, sensors: List[SensorInstrument]):
        if not isinstance(sensors, list):
            raise TypeError(f'Expected sensors to be list, got {type(sensors).__name__}')

        for sensor in sensors:
            if not isinstance(sensor, SensorInstrument):
                raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
            idx = self.sensor2idx(sensor)
            self.beginRemoveRows(QModelIndex(), idx.row(), idx.row())
            self.mSensors.remove(sensor)
            self.endRemoveRows()

    def sensor2idx(self, sensor: SensorInstrument) -> QModelIndex:

        if sensor not in self.mSensors:
            return QModelIndex()
        row = self.mSensors.index(sensor)
        return self.createIndex(row, 0, sensor)

    def addSensors(self, sensors: List[SensorInstrument]):
        if not isinstance(sensors, list):
            raise TypeError(f'Expected sensors to be list, got {type(sensors).__name__}')
        n = len(sensors)

        if n > 0:
            self.beginInsertRows(QModelIndex(), self.rowCount(), self.rowCount() + n - 1)
            self.mSensors.extend(sensors)
            self.endInsertRows()

    def setSpecs(self, specs: dict):
        sensors = []
        for sid, sensorSpecs in specs.items():
            if not isinstance(sid, str):
                raise TypeError(f'Expected sid to be str, got {type(sid).__name__}')
            if not isinstance(sensorSpecs, dict):
                raise TypeError(f'Expected sensorSpecs to be dict, got {type(sensorSpecs).__name__}')
            sensor = SensorInstrument(sid)
            # apply specs to sensor instance
            sensor.setName(sensorSpecs.get('name', sensor.name()))
            sensors.append(sensor)
        self.clear()
        self.addSensors(sensors)

    def specs(self) -> dict:
        """
        Returns the specifications for each stored sensor
        :return:
        :rtype:
        """
        specs = dict()
        for sensor in self.mSensors:
            if not isinstance(sensor, SensorInstrument):
                raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
            s = {'name': sensor.name()}
            specs[sensor.id()] = s
        return specs

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return len(self.mSensors)

    def columnNames(self) -> List[str]:
        return [self.mCNKey, self.mCNName]

    def columnCount(self, parent: QModelIndex):
        return len(self.columnNames())

    def flags(self, index: QModelIndex):
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        cn = self.columnNames()[index.column()]
        if cn == self.mCNName:
            flags = flags | Qt.ItemFlag.ItemIsEditable

        return flags

    def headerData(self, section, orientation, role):
        if not isinstance(section, int):
            raise TypeError(f'Expected section to be int, got {type(section).__name__}')
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columnNames()[section]
        elif orientation == Qt.Orientation.Vertical and role == Qt.ItemDataRole.DisplayRole:
            return section + 1
        else:
            return None

    def sensor(self, index) -> SensorInstrument:
        if isinstance(index, int):
            return self.mSensors[index]
        else:
            return self.mSensors[index.row()]

    def sensorIDDisplayString(self, sensor: SensorInstrument) -> str:
        """
        Returns a short representation of the sensor id, e.g. "6bands(Int16)@30m"
        :param sensor:
        :type sensor:
        :return:
        :rtype:
        """
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')

        s = '{}band({})@{}m'.format(sensor.nb, gdal.GetDataTypeName(sensor.dataType), sensor.px_size_x)
        if sensor.wl is not None and sensor.wlu is not None:
            if sensor.nb == 1:
                s += ',{}{}'.format(sensor.wl[0], sensor.wlu)
            else:
                s += ',{}-{}{}'.format(sensor.wl[0], sensor.wl[-1], sensor.wlu)
        return s

    def data(self, index: QModelIndex, role: int):

        if not index.isValid():
            return None

        sensor = self.sensor(index)
        cn = self.columnNames()[index.column()]

        if role in [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole]:
            if cn == self.mCNName:
                return sensor.name()
            if cn == self.mCNKey:
                return self.sensorIDDisplayString(sensor)

        if role in [Qt.ItemDataRole.ToolTipRole]:
            if cn == self.mCNName:
                return sensor.name()
            if cn == self.mCNKey:
                return sensor.id().replace(', "', '\n "')

        if role == Qt.ItemDataRole.BackgroundRole and not (self.flags(index) & Qt.ItemFlag.ItemIsEditable):
            return QColor('gray')

        if role == Qt.ItemDataRole.UserRole:
            return sensor

        return None

    def setData(self, index: QModelIndex, value: Any, role: int = ...) -> bool:

        if not index.isValid():
            return False

        changed = False
        sensor = self.sensor(index)
        cn = self.columnNames()[index.column()]

        if cn == self.mCNName and isinstance(value, str):
            sensor.setName(value)
            changed = True

        if changed:
            self.dataChanged.emit(index, index, [role])
        return changed
