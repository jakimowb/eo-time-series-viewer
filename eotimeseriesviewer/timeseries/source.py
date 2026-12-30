import json
from functools import cached_property
from itertools import tee
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, List, Optional, Tuple, Union

from osgeo import gdal
from qgis.PyQt.QtCore import QMetaType, QPoint
from qgis.PyQt.QtCore import QObject
from qgis.PyQt.QtCore import pyqtSignal, QDateTime, QMimeData, Qt
from qgis.core import QgsCoordinateReferenceSystem, QgsDateTimeRange, QgsExpressionContextScope, QgsGeometry, \
    QgsMimeDataUtils, QgsRasterLayer, QgsRasterLayerTemporalProperties
from qgis.core import Qgis, QgsCoordinateTransform, QgsCoordinateTransformContext, QgsFeature, QgsField, QgsFields, \
    QgsProject

from eotimeseriesviewer.dateparser import DateTimePrecision, ImageDateUtils, datasetMetadata
from eotimeseriesviewer.qgispluginsupport.qps.utils import SpatialExtent, px2geo
from eotimeseriesviewer.sensors import create_sensor_id, SensorInstrument

if TYPE_CHECKING:
    from eotimeseriesviewer.timeseries.timeseries import TimeSeries


class TimeSeriesException(Exception):
    pass


class SourceLoadingContext:
    """Projection and transform cache for one worker or synchronous import."""

    def __init__(self, transformContext: QgsCoordinateTransformContext):
        self.context = transformContext
        self.target = QgsCoordinateReferenceSystem('EPSG:4326')
        self.projections = {}
        self.transforms = {}

    def crs(self, projection: str) -> QgsCoordinateReferenceSystem:
        if projection not in self.projections:
            self.projections[projection] = QgsCoordinateReferenceSystem(projection)
        return QgsCoordinateReferenceSystem(self.projections[projection])

    def transform(self, crs: QgsCoordinateReferenceSystem) -> QgsCoordinateTransform:
        key = crs.authid() or crs.toWkt()
        transform = self.transforms.get(key)
        if transform is None or transform.sourceCrs() != crs:
            transform = QgsCoordinateTransform(crs, self.target, self.context)
            self.transforms[key] = transform
        return transform


def datasetExtent(ds: gdal.Dataset,
                  context: Optional[SourceLoadingContext] = None) -> Tuple[QgsCoordinateReferenceSystem, QgsGeometry]:
    """
    Returns the CRS and the extent as QgsGeometry of a gdal.Dataset
    :param ds:
    :return:
    """
    if not isinstance(ds, gdal.Dataset):
        raise TypeError(f'Expected ds to be gdal.Dataset, got {type(ds).__name__}')

    gt = ds.GetGeoTransform()
    ul = px2geo(QPoint(0, 0), gt, pxCenter=False)
    ur = px2geo(QPoint(ds.RasterXSize, 0), gt, pxCenter=False)
    lr = px2geo(QPoint(ds.RasterXSize, ds.RasterYSize), gt, pxCenter=False)
    ll = px2geo(QPoint(0, ds.RasterYSize), gt, pxCenter=False)
    projection = ds.GetProjectionRef()
    crs = context.crs(projection) if context else QgsCoordinateReferenceSystem(projection)
    extent = QgsGeometry.fromPolygonXY([[ul, ur, lr, ll, ul]])
    return crs, extent


class TimeSeriesSource(object):
    """Provides information on source images"""

    MIMEDATA_FORMATS = ['text/uri-list']

    MKeyDateTime = 'datetime'
    MKeySource = 'source'
    MKeyProvider = 'provider'
    MKeyName = 'name'
    MKeySensor = 'sensor'
    MKeyDimensions = 'dims'
    MKeyCrs = 'crs'
    MKeyExtent = 'extent'
    MKeyIsVisible = 'visible'

    @classmethod
    def fromMimeData(cls, mimeData: QMimeData) -> List['TimeSeriesSource']:
        sources = []
        if mimeData.hasUrls():
            for url in mimeData.urls():
                try:
                    # print(url)
                    tss = TimeSeriesSource.create(url)
                    if isinstance(tss, TimeSeriesSource):
                        sources.append(tss)
                except Exception:
                    print(f"Unable to extract time series source from URL {url}")
        return sources

    @classmethod
    def fromJson(cls, jsonData: str) -> 'TimeSeriesSource':
        """
        Returns a TimeSeriesSource from its JSON representation
        :param jsonData:
        :return:
        """

        data = json.loads(jsonData)

        return cls.fromMap(data)

    @classmethod
    def fromMap(cls, d: dict, sid: Union[None, str, dict] = None, *,
                context: Optional[SourceLoadingContext] = None) -> 'TimeSeriesSource':
        provider = d[TimeSeriesSource.MKeyProvider]
        source = d[TimeSeriesSource.MKeySource]
        name = d.get(TimeSeriesSource.MKeyName, '')

        if sid is None:
            sid = d.get(TimeSeriesSource.MKeySensor)

        if not isinstance(sid, (str, dict)):
            raise TypeError(f'Expected sid to be str or dict, got {type(sid).__name__}')
        if isinstance(sid, dict):
            sid = json.dumps(sid, ensure_ascii=False, sort_keys=True)

        dtg = d[TimeSeriesSource.MKeyDateTime]
        crs = d[TimeSeriesSource.MKeyCrs]
        extent = d[TimeSeriesSource.MKeyExtent]
        dims = d[TimeSeriesSource.MKeyDimensions]
        visible = d.get(TimeSeriesSource.MKeyIsVisible, True)

        # Serialized footprints are geographic even when the raster uses a projected CRS.
        tss = cls(source, dtg, sid, dims, crs, extent, provider, name=name, context=context, extentInWgs84=True)
        tss.setIsVisible(visible)
        return tss

    def qgsMimeDataUtilsUri(self) -> QgsMimeDataUtils.Uri:

        uri = QgsMimeDataUtils.Uri(self.asRasterLayer())
        return uri

    @classmethod
    def px2geo(cls, x, y, gt) -> Tuple[float, float]:
        return (gt[0] + x * gt[1] + y * gt[2],
                gt[3] + x * gt[4] + y * gt[5])

    @classmethod
    def fromGDALDataset(cls,
                        ds: Union[str, Path, gdal.Dataset],
                        dtg: Optional[QDateTime] = None,
                        name: Optional[str] = None, *,
                        context: Optional[SourceLoadingContext] = None) -> 'TimeSeriesSource':

        if isinstance(ds, (str, Path)):
            ds = gdal.Open(str(ds))

        if not isinstance(ds, gdal.Dataset):
            raise AssertionError(f'Unable to open {ds} as gdal.Dataset')

        crs, extent = datasetExtent(ds, context)
        if not crs.isValid():
            raise ValueError('Invalid coordinate reference system')

        # Both parsers scan the same domains. Read each domain only once per dataset.
        metadata = datasetMetadata(ds)
        if dtg is None:
            dates, metadata = tee(metadata)
            dtg = ImageDateUtils.dateTimeFromGDALDataset(ds, metadata=dates)
            del dates
        if not isinstance(dtg, QDateTime):
            raise TypeError(f'Expected dtg to be QDateTime, got {type(dtg).__name__}')
        if not dtg.isValid():
            raise ValueError('Expected a valid observation date')

        if not isinstance(name, str):
            name = Path(ds.GetDescription()).name

        sid = create_sensor_id(ds, metadata=metadata)
        dims = [ds.RasterCount, ds.RasterYSize, ds.RasterXSize]
        tss = TimeSeriesSource(
            source=ds.GetDescription(),
            dtg=dtg,
            sid=sid,
            dims=dims,
            crs=crs,
            extent=extent,
            provider='gdal',
            name=name,
            context=context
        )
        return tss

    @classmethod
    def fromQgsRasterLayer(cls,
                           layer: QgsRasterLayer,
                           dtg: Optional[QDateTime] = None,
                           name: Optional[str] = None):

        if not isinstance(layer, QgsRasterLayer):
            raise TypeError(f'Expected layer to be QgsRasterLayer, got {type(layer).__name__}')
        if not layer.isValid():
            raise ValueError('Expected a valid raster layer')
        if dtg is None:
            dtg = ImageDateUtils.dateTimeFromLayer(layer)
        if not isinstance(dtg, QDateTime):
            raise TypeError(f'Expected dtg to be QDateTime, got {type(dtg).__name__}')
        if not dtg.isValid():
            raise ValueError('Expected a valid observation date')
        if name is None:
            name = layer.name()
            if name == '':
                name = Path(layer.source()).name
        if not isinstance(name, str):
            raise TypeError(f'Expected name to be str, got {type(name).__name__}')
        if not name:
            raise ValueError('Name must be a nonempty string')

        sid = create_sensor_id(layer)
        dims = [layer.bandCount(), layer.height(), layer.width()]
        tss = TimeSeriesSource(
            source=layer.source(),
            dtg=dtg,
            sid=sid,
            dims=dims,
            crs=layer.crs(),
            extent=QgsGeometry.fromRect(layer.extent()),
            provider='gdal',
            name=name
        )
        return tss

    @classmethod
    def create(cls, source: Union[QgsRasterLayer, str, Path], *,
               context: Optional[SourceLoadingContext] = None) -> 'TimeSeriesSource':
        """
        Reads the argument and returns a TimeSeriesSource
        :param source: gdal.Dataset, str or QgsRasterLayer
        :return: TimeSeriesSource
        """
        if isinstance(source, QgsRasterLayer):
            return cls.fromQgsRasterLayer(source)
        else:
            return cls.fromGDALDataset(source, context=context)

    FIELDS = QgsFields()
    FIELDS.append(QgsField(MKeySource, QMetaType.Type.QString))
    FIELDS.append(QgsField(MKeyName, QMetaType.Type.QString))
    FIELDS.append(QgsField(MKeyProvider, QMetaType.Type.QString))
    FIELDS.append(QgsField(MKeySensor, QMetaType.Type.QString))
    FIELDS.append(QgsField(MKeyDateTime, QMetaType.Type.QDateTime))

    def __init__(self,
                 source: str,
                 dtg: Union[str, QDateTime],
                 sid: str,
                 dims: List[int],
                 crs: Union[str, QgsCoordinateReferenceSystem],
                 extent: Union[str, QgsGeometry],
                 provider: str = 'gdal',
                 name: Optional[str] = None, *,
                 context: Optional[SourceLoadingContext] = None,
                 extentInWgs84: bool = False):
        """
        :param source: path to source
        :param dtg: date-time of observation
        :param sid: sensor id
        :param dims: source dimensions (nb, nl, ns)
        :param crs: source native coordinate reference system
        :param extent: Raster footprint in the source CRS unless extentInWgs84 is set.
        :param extentInWgs84: The footprint was stored in EPSG:4326 by asMap().
        :param provider: QgsRasterLayer provider, defaults to 'gdal'
        :param name: name of source
        """

        dtg = ImageDateUtils.datetime(dtg)
        if isinstance(crs, str):
            crs = context.crs(crs) if context else QgsCoordinateReferenceSystem(crs)
        if isinstance(extent, str):
            extent = QgsGeometry.fromWkt(extent)

        if not isinstance(sid, str):
            raise TypeError(f'Expected sid to be str, got {type(sid).__name__}')
        if not isinstance(source, str):
            raise TypeError(f'Expected source to be str, got {type(source).__name__}')
        if not source:
            raise ValueError('Source must be a nonempty string')
        if not isinstance(dtg, QDateTime):
            raise TypeError(f'Expected dtg to be QDateTime, got {type(dtg).__name__}')
        if not dtg.isValid():
            raise ValueError('Expected a valid observation date')
        if not isinstance(crs, QgsCoordinateReferenceSystem):
            raise TypeError(f'Expected crs to be QgsCoordinateReferenceSystem, got {type(crs).__name__}')
        if not crs.isValid():
            raise ValueError('Expected a valid coordinate reference system')
        if not isinstance(extent, QgsGeometry):
            raise TypeError(f'Expected extent to be QgsGeometry, got {type(extent).__name__}')

        if not isinstance(dims, (list, tuple)):
            raise TypeError(f'Expected dims to be list or tuple, got {type(dims).__name__}')
        if len(dims) != 3:
            raise ValueError('Expected three raster dimensions')
        for d in dims:
            if not isinstance(d, int):
                raise TypeError(f'Expected d to be int, got {type(d).__name__}')
            if d <= 0:
                raise ValueError('Raster dimensions must be positive integers')

        if not extent.isSimple():
            raise ValueError('Expected a simple extent geometry')
        if context is None:
            context = SourceLoadingContext(QgsProject.instance().transformContext())
        transformed = QgsGeometry(extent)
        direction = Qgis.TransformDirection.Reverse if extentInWgs84 else Qgis.TransformDirection.Forward
        if transformed.transform(context.transform(crs), direction) != Qgis.GeometryOperationResult.Success:
            raise RuntimeError(f'Failed to transform the footprint of {source}')
        self._geometry = QgsGeometry(extent) if extentInWgs84 else transformed
        native = transformed if extentInWgs84 else extent
        self.mCrs: QgsCoordinateReferenceSystem = crs
        self.mSource: str = source
        self.mSourceExtent = SpatialExtent(crs, native.boundingBox())
        self.mName: Optional[str] = name
        self.mProvider: str = provider
        self.mSid: str = sid
        self.mDims = dims
        self.mIsVisible: bool = True
        self.mDTG: QDateTime = dtg

        # will be set later
        self.mTimeSeriesDate: Optional[TimeSeriesDate] = None

    def geometry(self) -> QgsGeometry:
        return QgsGeometry(self._geometry)

    def provider(self) -> str:
        return self.mProvider

    def nb(self) -> int:
        """
        Returns the number of bands.
        :return: int
        """
        return self.mDims[0]

    def nl(self) -> int:
        """
        Returns the number of lines.
        :return: int
        """
        return self.mDims[1]

    def ns(self) -> int:
        """
        Returns the number of samples.
        :return: int
        """
        return self.mDims[2]

    def source(self) -> str:
        """
        Returns the source uri.
        :return: str
        """
        return self.mSource

    def isMissing(self):
        from eotimeseriesviewer.mapcanvas import MapCanvas
        return self.mSource in MapCanvas.MISSING_SOURCES

    def clone(self):
        return TimeSeriesSource(self.asRasterLayer(False), self.mDTG)

    def asMap(self) -> dict:

        d = {self.MKeySource: self.mSource,
             self.MKeyName: self.mName,
             self.MKeyProvider: self.mProvider,
             self.MKeySensor: json.loads(self.mSid),
             self.MKeyDateTime: self.mDTG.toString(Qt.DateFormat.ISODate),
             self.MKeyExtent: self._geometry.asWkt(),
             self.MKeyDimensions: self.mDims,
             self.MKeyCrs: self.mCrs.toWkt(),
             self.MKeyIsVisible: self.mIsVisible,
             }

        return d

    def json(self) -> str:
        """
        JSON representation of this for fast restore
        :return:
        """
        return json.dumps(self.asMap(), ensure_ascii=False)

    def name(self) -> Optional[str]:
        """
        Returns a name for this data source
        :return:
        """
        return self.mName

    def asRasterLayer(self, loadDefaultStyle: bool = False) -> QgsRasterLayer:
        loptions = QgsRasterLayer.LayerOptions(loadDefaultStyle=loadDefaultStyle)
        lyr = QgsRasterLayer(self.mSource, self.mName, self.mProvider, options=loptions)
        tprop: QgsRasterLayerTemporalProperties = lyr.temporalProperties()
        tprop.setIsActive(True)
        tprop.setMode(QgsRasterLayerTemporalProperties.TemporalMode.ModeFixedTemporalRange)
        lyr.setCustomProperty(ImageDateUtils.PROPERTY_KEY, self.dtg().toString(Qt.DateFormat.ISODate))
        lyr.setCustomProperty(SensorInstrument.PROPERTY_KEY, self.sid())
        tprop.setFixedTemporalRange(QgsDateTimeRange(self.dtg(), self.dtg()))
        return lyr

    def crsWkt(self) -> str:
        return self.crs().toWkt()

    def sid(self) -> str:
        """
        Returns the sensor id
        :return: str
        """
        return self.mSid

    def setTimeSeriesDate(self, tsd: 'TimeSeriesDate'):
        """
        Sets the parent TimeSeriesDate
        :param tsd: TimeSeriesDate
        """
        if not isinstance(tsd, TimeSeriesDate):
            raise TypeError(f'Expected tsd to be TimeSeriesDate, got {type(tsd).__name__}')
        self.mTimeSeriesDate = tsd

    def timeSeriesDate(self) -> 'TimeSeriesDate':
        return self.mTimeSeriesDate

    def dtg(self) -> QDateTime:
        """
        Returns the Date-Time-Group this observation is related to
        :return: QDateTime
        """
        return self.mDTG

    def crs(self) -> QgsCoordinateReferenceSystem:
        """
        Returns the coordinate system as QgsCoordinateReferenceSystem
        :return:
        :rtype:
        """
        return self.mCrs

    def spatialExtent(self, source_crs: bool = True) -> SpatialExtent:
        """
        Returns the source bounding box
        :param source_crs: if True (default) the extent is returned in the source CRS, otherwise in EPSG 4326.
        :return: SpatialExtent
        """
        if source_crs:
            if self.mSourceExtent is None:
                self.mSourceExtent = SpatialExtent.fromRasterSource(self.mSource)
            return self.mSourceExtent
        else:
            return SpatialExtent(QgsCoordinateReferenceSystem('EPSG:4326'), self.geometry().boundingBox())

    def asDataset(self) -> gdal.Dataset:
        """
        Returns the source as gdal.Dataset
        :return:
        :rtype:
        """
        return gdal.Open(self.mSource)

    @cached_property
    def mFeature(self) -> QgsFeature:
        feature = QgsFeature(self.FIELDS, hash(self.mSource))
        feature.setGeometry(self._geometry)
        feature.setAttributes([self.mSource, self.mName, self.mProvider, self.mSid, self.mDTG])
        return feature

    def feature(self) -> QgsFeature:
        return self.mFeature

    def isVisible(self) -> bool:
        return self.mIsVisible

    def setIsVisible(self, b: bool):
        if not isinstance(b, bool):
            raise TypeError(f'Expected b to be bool, got {type(b).__name__}')
        self.mIsVisible = b

    def __eq__(self, other):
        if not isinstance(other, TimeSeriesSource):
            return False
        return self.mSource == other.mSource

    def __lt__(self, other):
        if not isinstance(other, TimeSeriesSource):
            raise TypeError(f'Expected other to be TimeSeriesSource, got {type(other).__name__}')
        return self.dtg() < other.dtg()

    def __hash__(self):
        return hash(self.mSource)


class TimeSeriesDate(QObject):
    """
    A container to store all source images related to a single observation date (range) and sensor.
    """
    # sigSourcesAdded = pyqtSignal(list)
    # sigSourcesRemoved = pyqtSignal(list)
    sigRemoveMe = pyqtSignal()

    cnUri = 'Source'
    cnNS = 'ns'
    cnNB = 'nb'
    cnNL = 'nl'
    cnCRS = 'crs'

    ColumnNames = [cnNB, cnNL, cnNS, cnCRS, cnUri]

    def __init__(self, dtr: QgsDateTimeRange, sensor: SensorInstrument):
        """
        Constructor
        :param dtr: np.datetime64,
        :param sensor: SensorInstrument
        """
        super(TimeSeriesDate, self).__init__()

        if not isinstance(dtr, QgsDateTimeRange):
            raise TypeError(f'Expected dtr to be QgsDateTimeRange, got {type(dtr).__name__}')
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')

        self.mSensor: SensorInstrument = sensor
        self.mDTR: QgsDateTimeRange = dtr

        self.mRow = -1
        self.mSources: List[TimeSeriesSource] = []
        self.mMasks = []
        self.mTimeSeries: Optional['TimeSeries'] = None

    def removeSource(self, source: TimeSeriesSource):

        if source in self.mSources:
            self.mSources.remove(source)

    def dateTimeRange(self) -> QgsDateTimeRange:
        return QgsDateTimeRange(self.mDTR.begin(), self.mDTR.end())

    def scope(self) -> QgsExpressionContextScope:

        scope = QgsExpressionContextScope(self.__class__.__name__)
        dtg0: QDateTime = self.dateTimeRange().begin()
        # d0: QDate = dtg0.date()

        scope.setVariable('date', dtg0.toString(Qt.DateFormat.ISODate))
        scope.setVariable('doy', ImageDateUtils.doiFromDateTime(dtg0))
        scope.setVariable('decimalYear', ImageDateUtils.decimalYear(dtg0))
        scope.setVariable('sensor', self.sensor().name())
        scope.setVariable('sensor_id', self.sensor().id())

        return scope

    def addSources(self,
                   sources: Union[TimeSeriesSource, List[TimeSeriesSource]]) -> List[TimeSeriesSource]:
        """
        Adds a time series source to this TimeSeriesDate
        :param sources: TimeSeriesSource or any argument accepted by TimeSeriesSource.create()
        :return: list of added TimeSeriesSources
        """
        if not isinstance(sources, list):
            sources = [sources]

        added = []
        for s in sources:
            if not isinstance(s, TimeSeriesSource):
                raise TypeError(f'Expected s to be TimeSeriesSource, got {type(s).__name__}')
            if s in self.mSources:
                continue

            self._appendSource(s)
            added.append(s)
        return added

    def _appendSource(self, source: TimeSeriesSource):
        """Append a source whose URI the caller has already checked for uniqueness."""
        source.setTimeSeriesDate(self)
        self.mSources.append(source)

    def checkState(self) -> Qt.CheckState:
        """
        Returns the checkstate according to the visibility of the TSDs TimeSeriesSources
        :return: Qt.CheckState
        """
        visible = [tss.isVisible() for tss in self]
        if all(visible):
            return Qt.CheckState.Checked
        if any(visible):
            return Qt.CheckState.PartiallyChecked
        return Qt.CheckState.Unchecked

    def sensor(self) -> SensorInstrument:
        """
        Returns the SensorInstrument
        :return: SensorInstrument
        """
        return self.mSensor

    def sources(self) -> List[TimeSeriesSource]:
        """
        Returns the source images
        :return: [list-of-TimeSeriesSource]
        """
        return self.mSources

    def sourceUris(self) -> List[str]:
        """
        Returns all source URIs as list of strings-
        :return: [list-of-str]
        """
        return [tss.source() for tss in self.sources()]

    def qgsMimeDataUtilsUris(self) -> list:
        """
        Returns all source URIs as list of QgsMimeDataUtils.Uri
        :return: [list-of-QgsMimedataUtils.Uris]
        """
        return [s.qgsMimeDataUtilsUri() for s in self.sources()]

    def dtg(self) -> QDateTime:
        """
        Returns the beginning date-time group (DTG) of the described date-time-range.
        :return: QDateTime
        """
        return self.mDTR.begin()

    def dtgString(self) -> str:

        prec = self.mTimeSeries.dateTimePrecision() if self.mTimeSeries else DateTimePrecision.Day
        return ImageDateUtils.dateString(self.dtg(), prec)

    def decimalYear(self) -> float:
        """
        Returns the observation date as decimal year (year + doy / (366+1) )
        :return: float
        """

        return ImageDateUtils.decimalYear(self.dtg())

    def year(self) -> int:
        """
        Returns the observation year
        :return: int
        """
        return self.dtg().date().year()

    def doy(self) -> int:
        """
        Returns the day of Year (DOY)
        :return: int
        """
        return ImageDateUtils.doiFromDateTime(self.dtg())

    def hasIntersectingSource(self, spatialExtent: SpatialExtent):
        for source in self:
            if not isinstance(source, TimeSeriesSource):
                raise TypeError(f'Expected source to be TimeSeriesSource, got {type(source).__name__}')
            ext = source.spatialExtent()
            if isinstance(ext, SpatialExtent):
                ext = ext.toCrs(spatialExtent.crs())
                if spatialExtent.intersects(ext):
                    return True
        return False

    def spatialExtent(self, crs: Optional[QgsCoordinateReferenceSystem] = None):
        """
        Returns the SpatialExtent of all data sources
        :return: SpatialExtent
        """
        ext = None
        for i, tss in enumerate(self.sources()):
            if not isinstance(tss, TimeSeriesSource):
                raise TypeError(f'Expected tss to be TimeSeriesSource, got {type(tss).__name__}')
            if i == 0:
                ext = tss.spatialExtent()
                if crs is None:
                    crs = ext.crs()
                else:
                    ext = ext.toCrs(crs)
            else:
                ext.combineExtentWith(tss.spatialExtent().toCrs(crs))
        return ext

    def imageBorders(self) -> QgsGeometry:
        """
        Retunrs the exact border polygon
        :return: QgsGeometry
        """

        return None

    def __repr__(self) -> str:
        """
        String representation
        :return:
        """
        return 'TimeSeriesDate({},{})'.format(str(self.mDTR), str(self.mSensor))

    def __eq__(self, other) -> bool:
        """
        Tow TimeSeriesDate instances are equal if they have the same date, sensor and sources.
        :param other: TimeSeriesDate
        :return: bool
        """
        if not isinstance(other, TimeSeriesDate):
            return False
        return self.id() == other.id() and self.mSources == other.mSources

    def __contains__(self, item):
        return item in self.mSources

    def __getitem__(self, slice):
        return self.mSources[slice]

    def __iter__(self) -> Iterator[TimeSeriesSource]:
        """
        Iterator over all sources
        """
        return iter(self.mSources)

    def __len__(self) -> int:
        """
        Returns the number of source images.
        :return: int
        """
        return len(self.mSources)

    def __lt__(self, other) -> bool:
        """
        :param other: TimeSeriesDate
        :return: bool
        """
        if not isinstance(other, TimeSeriesDate):
            raise TypeError(f'Expected other to be TimeSeriesDate, got {type(other).__name__}')
        if self.dtg() < other.dtg():
            return True
        elif self.dtg() > other.dtg():
            return False
        else:
            return self.sensor().id() < other.sensor().id()

    def id(self) -> Tuple[QgsDateTimeRange, str]:
        """
        :return: tuple
        """
        return self.mDTR, self.mSensor.id()

    def __hash__(self):
        return hash(str(self.id()))
