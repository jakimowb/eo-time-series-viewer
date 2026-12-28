import datetime
import hashlib
import json
import multiprocessing
import os
import random
import shutil
import subprocess  # nosec B404
import sys
import unittest
import warnings
from pathlib import Path
from typing import Union, Optional
from unittest import TestCase

from osgeo import ogr, gdal, osr

from scripts.load_eotsv_profiles import create_profile_layer, points_info, SourceInfoProvider, read_profiles, \
    file_search

if sys.platform != 'win32':
    multiprocessing.set_start_method('spawn', force=True)

DIR_REPO = Path(__file__).parents[1]
EXAMPLE_DATA = DIR_REPO / 'example'
DATA_Images = EXAMPLE_DATA / 'Images'
DATA_L8 = DATA_Images / '2014-05-23_LC82270652014143LGN00_BOA.tif'
DATA_Points = EXAMPLE_DATA / 'example_points.geojson'

FORCE_CUBE = Path(os.environ.get('FORCE_CUBE', '-'))


class TestGDALProfileLoading(TestCase):

    def assertIsProfileDictionary(self, data):
        self.assertIsInstance(data, dict)
        n = None

        values = data.get('values')
        sensor_ids = data.get('sensor_ids')
        sensor = data.get('sensor')
        date = data.get('date')
        self.assertIsInstance(values, list)
        self.assertIsInstance(sensor_ids, list)
        self.assertIsInstance(sensor, list)
        self.assertIsInstance(date, list)
        n = len(values)
        self.assertTrue(n > 0, msg='expected at least one profile')
        self.assertEqual(len(sensor), n, msg=f'expected {n} sensor ids, got {len(sensor)}')
        self.assertEqual(len(date), n, msg=f'expected {n} dates, got {len(date)}')

        sensor_ids = [json.loads(s) if isinstance(s, str) else s for s in sensor_ids]
        for s in sensor_ids:
            self.assertIsInstance(s, dict)

        for i, profile in enumerate(values):
            sid = sensor_ids[sensor[i]]
            self.assertEqual(len(profile), sid['nb'], msg=f'expected {sid["nb"]} bands, got {len(profile)}')
            d = date[i]
            # d_iso = datetime.datetime.fromisoformat(d)
            datetime.datetime.fromisoformat(d)

    def assertIsProfileLayer(self, source,
                             field: str = 'profiles',
                             layer: Union[str, int] = 0):
        if isinstance(source, (str, Path)):
            source: ogr.DataSource = ogr.Open(str(source))
            self.assertIsInstance(source, ogr.DataSource)

            if isinstance(layer, int):
                lyr = source.GetLayer(layer)
            elif isinstance(layer, str):
                lyr = source.GetLayerByName(layer)
            else:
                lyr = None
            self.assertIsInstance(lyr, ogr.Layer)
            self.assertTrue(lyr.GetFeatureCount() > 0)
            for f in lyr:
                self.assertIsInstance(f, ogr.Feature)
                dump = f.GetFieldAsString(field)
                if dump != '':
                    d = json.loads(dump)
                    self.assertIsProfileDictionary(d)

    def createTestOutputDirectory(self,
                                  root: Optional[str] = 'test-outputs',
                                  subdir: Optional[Union[str, Path]] = None,
                                  cleanup: bool = False,
                                  max_length: int = 200) -> Path:
        """
        Returns the path to a test output directory.
        Defaults to: <repo>/<root>/<test module>/<test class>/<test method>

        :param max_length: the maximum length of the path. If the path exceeds this limit, it will be hashed
                           and the has used for a directory <DIR_REPO>/<root>/<hash>.
        :param root: str, name of the folder for test output below the repository root. Defaults to <repo>/test-outputs.
        :param subdir: str or Path with subdirectories to append.
        :param cleanup: bool, set True to delete existing test ouptuts.
        :return: Path
        """
        """
        :return:
        """

        folders = []
        if hasattr(self, '__class__'):
            folders.append(self.__class__.__module__)
            folders.append(self.__class__.__name__)
        else:
            folders.append(self.__name__)

        if hasattr(self, '_testMethodName'):
            folders.append(self._testMethodName)

        if subdir:
            subdir = Path(subdir)
            folders.append(subdir)

        p = Path(DIR_REPO) / root / Path(*folders)

        if len(p.as_posix()) > max_length:
            p2 = Path(DIR_REPO) / root / hashlib.md5(p.as_posix().encode(), usedforsecurity=False).hexdigest()
            info = [f'Path exceeds max_length ({max_length}: {p}).',
                    f'Use MD5 hash instead: {p2}']
            warnings.warn('\n'.join(info), stacklevel=2)
            p = p2

        if cleanup and p.exists() and p.is_dir():
            shutil.rmtree(p)
        os.makedirs(p, exist_ok=True)
        return p

    def test_create_profile_layer(self):
        dir_rasters = DATA_Images
        path_vector = DATA_Points

        test_outputs = self.createTestOutputDirectory()
        path_vector_out = test_outputs / 'test_vector.geojson'
        ref = ogr.Open(path_vector)
        lyr = ref.GetLayer(0)

        output_field = 'my_profiles42'
        ds2, tps = create_profile_layer(dir_rasters, path_vector,
                                        output_vector=path_vector_out,
                                        output_field=output_field)

        self.assertIsInstance(ds2, gdal.Dataset)
        del ds2
        self.assertIsInstance(tps, dict)

        ds2 = ogr.Open(str(path_vector_out))

        lyr2 = ds2.GetLayer(0)
        self.assertIsInstance(lyr2, ogr.Layer)
        # assert lyr2.GetFeatureCount() == lyr.GetFeatureCount()

        field_names = [f.GetName() for f in lyr2.schema]
        i = field_names.index(output_field)
        n2 = 0
        for f in lyr2:
            f: ogr.Feature
            fid = f.GetFID()

            dataLyr = f.GetField(i)
            dataTps = tps.get(fid)

            if isinstance(dataLyr, str):
                dataLyr = json.loads(dataLyr)

            self.assertEqual(dataLyr, dataTps)
            n2 += 1
        self.assertEqual(n2, lyr.GetFeatureCount())
        self.assertIsProfileLayer(path_vector_out, field='my_profiles42')

        # TSV = EOTimeSeriesViewer()
        # TSV.loadExampleTimeSeries(loadAsync=False)
        # TSV.addVectorData(path_vector_out)
        # self.showGui(TSV.ui)
        # TSV.close()

    def test_read_profiles_parallel(self):

        dir_rasters = DATA_Images
        path_vector = DATA_Points

        test_outputs = self.createTestOutputDirectory()
        path_vector_out = test_outputs / 'test_vector_parallel.geojson'
        # ref = ogr.Open(path_vector)
        # lyr = ref.GetLayer(0)

        ds_out, profiles = create_profile_layer(
            rasters=str(dir_rasters),
            vector=str(path_vector),
            pattern='rx:.*\\.tif$',
            n_jobs=3,
            output_vector=str(path_vector_out),
            output_field='my_profiles12'
        )

        self.assertIsProfileLayer(path_vector_out, 'my_profiles12')

    def test_read_profiles(self):
        files = [DATA_L8]

        path_vector = DATA_Points
        ds_vector = ogr.Open(path_vector)
        pts, srs_wkt = points_info(ds_vector.GetLayer())

        results, errors = read_profiles(files, pts, srs_wkt)

        self.assertIsInstance(results, list)
        for item in results:
            self.assertIsInstance(item, dict)

            ds_raster = gdal.Open(item.get('source'))
            self.assertIsInstance(ds_raster, gdal.Dataset)

            nodata = item.get('nodata')
            self.assertIsInstance(nodata, list)
            self.assertEqual(len(nodata), ds_raster.RasterCount)

            dtg = item.get('dtg')
            self.assertIsInstance(dtg, str)
            self.assertIsInstance(datetime.datetime.fromisoformat(dtg), datetime.datetime)

            sid = item.get('sid')
            self.assertIsInstance(sid, str)
            self.assertIsInstance(json.loads(sid), dict)

            profiles = item.get('profiles')
            self.assertIsInstance(profiles, dict)
            for fid, profile in profiles.items():
                self.assertIn(fid, pts)
                self.assertIsInstance(profile, list)
                self.assertEqual(len(profile), ds_raster.RasterCount)

        # we need to be able to write the results to JSON
        path_json = self.createTestOutputDirectory() / 'test_profiles.json'
        with open(path_json, 'w') as f:
            json.dump(results, f, indent=4)

    script_path = DIR_REPO / 'scripts' / 'load_eotsv_profiles.py'

    def call_cli(self, *args):
        cmd = [sys.executable, str(self.script_path)]
        for a in args:
            cmd.extend(str(a).split())

        result = subprocess.run(  # nosec B603 # input is trusted here
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        # For debugging on failure
        err = f'{result.stderr}'
        if result.returncode != 0:
            print("STDOUT:\n", result.stdout)
            print("STDERR:\n", err)

        self.assertEqual(result.returncode, 0, err + f'\ngdal: {gdal.VersionInfo("RELEASE_NAME")}')

    @unittest.skipIf(not FORCE_CUBE.is_dir(), 'FORCE_CUBE undefined / not a directory')
    def test_read_cli_force(self):

        test_outputs = self.createTestOutputDirectory()
        path_vector = test_outputs / 'test_vector_inout.geojson'
        if path_vector.exists():
            path_vector.unlink()

        n_pts = 30
        for file in file_search(FORCE_CUBE, pattern='*.tif', recursive=True):

            ds = gdal.Open(str(file))
            # create a vector file with n_pts points, of which 1/3 are outside the spatial extent of the raster
            info = gdal.Info(ds, format='json')

            wgs84Extent = info['wgs84Extent']['coordinates'][0]
            x = [p[0] for p in wgs84Extent]
            y = [p[1] for p in wgs84Extent]

            minx, maxx = min(x), max(x)
            miny, maxy = min(y), max(y)
            w = maxx - minx
            h = maxy - miny

            drv: gdal.Driver = gdal.GetDriverByName('GeoJSON')
            ds_vec = drv.Create(str(path_vector), 0, 0, 0, gdal.GDT_Unknown)
            srs = osr.SpatialReference()
            srs.ImportFromEPSG(4326)
            lyr = ds_vec.CreateLayer('points', srs, ogr.wkbPoint)
            lyr.CreateField(ogr.FieldDefn('name', ogr.OFTString))
            n_in = int(n_pts * 2 / 3)

            for i in range(n_pts):
                is_inside = i < n_in

                if is_inside:
                    x = random.uniform(minx, maxx)  # nosec B311 # Test data, no security impact
                    y = random.uniform(miny, maxy)  # nosec B311 # Test data, no security impact
                else:
                    # create point outside
                    if random.choice([True, False]):  # nosec B311 # Test data, no security impact
                        x = maxx + random.uniform(0.0001, 0.5 * w)  # nosec B311 # Test data, no security impact
                    else:
                        x = minx - random.uniform(0.0001, 0.5 * w)  # nosec B311 # Test data, no security impact
                    if random.choice([True, False]):  # nosec B311 # Test data, no security impact
                        y = maxy + random.uniform(0.0001, 0.5 * h)  # nosec B311 # Test data, no security impact
                    else:
                        y = miny - random.uniform(0.0001, 0.5 * h)  # nosec B311 # Test data, no security impact

                feat = ogr.Feature(lyr.GetLayerDefn())
                geom = ogr.Geometry(ogr.wkbPoint)
                geom.AddPoint(x, y)
                feat.SetGeometry(geom)
                feat.SetField('name', f'Random point {i}')
                lyr.CreateFeature(feat)
            del ds_vec
            break

        cli_args = [r'-p rx:(X0012).*\.tif$',
                    '-r',
                    # '--n_max 10',
                    '--field myfield',
                    '-j 3',
                    f'{path_vector}', f'{FORCE_CUBE}'
                    ]
        self.call_cli(*cli_args)

        from qgis.core import QgsVectorLayer
        lyr = QgsVectorLayer(str(path_vector))
        self.assertIn('myfield', lyr.fields().names())
        self.assertEqual(lyr.featureCount(), n_pts)
        self.assertEqual(lyr.fields()['myfield'].editorWidgetSetup().type(), 'Temporal Profile')

    def test_read_cli(self):

        dir_rasters = DATA_Images

        test_outputs = self.createTestOutputDirectory()

        path_vector = test_outputs / 'test_vector_inout.geojson'
        shutil.copy(DATA_Points, path_vector)

        cli_args = ["-p *.tif",
                    '-j 3',
                    f'{path_vector}', f'{dir_rasters}',
                    ]
        self.call_cli(*cli_args)

        path_vector = test_outputs / 'test_vector_in.geojson'
        shutil.copy(DATA_Points, path_vector)
        path_vector_out = test_outputs / 'test_vector_out.geojson'

        cli_args = ['-p *.tif',
                    '-j 3',
                    f'-o {path_vector_out}',
                    f'{path_vector}',
                    f'{dir_rasters}',
                    ]
        self.call_cli(*cli_args)

    def test_read_sensorinfo(self):
        creator = SourceInfoProvider

        ds = creator.dataset(DATA_L8)
        self.assertIsInstance(ds, gdal.Dataset)

        wl, wlu = creator.wavelengths(ds)

        self.assertIsInstance(wl, list)
        self.assertIsInstance(wlu, str)

        dtg = creator.datetime(ds)

        self.assertIsInstance(dtg, datetime.datetime)

        # sid = creator.wavelengths(ds)
        creator.wavelengths(ds)

        dir_images = DIR_REPO / 'eotimeseriesviewer/qgispluginsupport/qpstestdata/wavelength'

        def test_wl_info(filename: str):
            path = dir_images / filename
            self.assertTrue(path.is_file(), msg=f'File not found: {path}')
            ds = creator.dataset(path)
            self.assertIsInstance(ds, gdal.Dataset, msg=f'Failed to load {path}')

            wl, wlu = creator.wavelengths(ds)
            self.assertIsInstance(wl, list)
            self.assertEqual(len(wl), ds.RasterCount)
            self.assertIsInstance(wlu, str)

        test_wl_info('envi_wl_implicit_nm.bsq')
        test_wl_info('envi_wl_fwhm.bsq')
        test_wl_info('gdal_wl_fwhm.tif')
        test_wl_info('gdal_wl_only.tif')
