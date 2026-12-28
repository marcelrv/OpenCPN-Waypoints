#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Create bridges & locks layers GPX file for OpenCPN
incl bedieningstijden en marifoonkanalen
@author: Marcel Verpaalen

using https://www.vaarweginformatie.nl/frp/main/#/page/services

"""
__author__ = "Marcel Verpaalen"
__copyright__ = "Copyright 2022"
__license__ = "AGPL 3.0"
__version__ = "1.0.5"
__updated__ = "2026-05-07"

import datetime
import json
import math
import os
import re
import sys
import time
import xml.etree.ElementTree as mod_etree
from zoneinfo import ZoneInfo

import gpxpy
import gpxpy.gpx
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Operating rule From/To are instants on 2000-01-01, Dutch local time
DUTCH_TIME = ZoneInfo('Europe/Amsterdam')

baseURL = 'https://www.vaarweginformatie.nl/wfswms/dataservice/1.3/'
workingFolder = './working/'
# Meaning of OperatingRule['Recommendation'], official labels (ERecommendation) from
# https://www.vaarweginformatie.nl/frp/assets/translations/nl.json
RECOMMENDATIONS = {
    'AFSC': 'Afschutten',
    'AFVT': 'Afvaart',
    'BERP': 'Uitsluitend voor beroepsvaart',
    'BSCH': 'Begeleide scheepvaart',
    'BVAF': 'Uitsl. beroepsvaart op afroep',
    'ETAA': 'Eindtijd afhankelijk aanbod',
    'FACO': 'Facultatieve opening',
    'GEEN': 'Geen bediening',
    'HAR': 'Alleen richting Haringvliet',
    'KAN': 'Alleen richting kanaal',
    'KONV': 'Konvooivaart',
    'OPEN': 'Staat (in het algemeen) open',
    'OPSC': 'Opschutten',
    'OPVT': 'Opvaart',
    'RECR': 'Recreatievaart',
    'STDU': 'Alleen de stad uit',
    'VERZ': 'Alleen op afroep',
    'ZELF': 'Zelfbediening',
    'ZUID': 'Alleen zuidgaand',
}
debugging = False
max_age = 60 * 60 * 24  # 24h
# (connect, read) seconds. The connect timeout includes the TLS handshake,
# which vaarweginformatie.nl sometimes takes more than 10 s to complete.
REQUEST_TIMEOUT = (30, 120)

# A run makes ~200 requests, so retry transient failures (timeouts, 5xx)
# a few times with backoff (2, 4, 8 s) before giving up and failing the run.
# Retry-After is ignored so the server cannot stretch the waits: this job holds
# the release slot shared with the Boeien workflow.
session = requests.Session()
session.mount('https://', HTTPAdapter(max_retries=Retry(
    total=3, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=['GET'], respect_retry_after_header=False)))
# The adapter retries above end once the response headers arrive; requests reads
# the body afterwards. Retry a stalled or broken body read separately.
BODY_RETRIES = 2


def get_json(url):
    """GET url and return the decoded JSON; failures that persist are raised."""
    for attempt in range(BODY_RETRIES + 1):
        response = session.get(url, timeout=REQUEST_TIMEOUT, stream=True)
        response.raise_for_status()
        try:
            response.content  # read the whole body
        except (requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError) as e:
            response.close()
            if attempt == BODY_RETRIES:
                raise
            wait = 2 ** (attempt + 1)
            print(f'Reading {url} failed ({e}), retrying in {wait} s', flush=True)
            time.sleep(wait)
            continue
        return response.json()


class BridgeInfo:
    """Create bridges and locks  waypoints."""

    def __init__(self, bridges, operatingtimes, radiocallinpoint, fairway, related=[], openings=[]):
        self.bridges = bridges
        self.operatingtimes = operatingtimes
        self.radiocallinpoint = radiocallinpoint
        self.fairway = fairway
        self.related = related
        self.openings = openings

    def find_id(self, data, id):
        for rec in data:
            if rec.get('Id') == id:
                return rec

    def get_vhf_channels(self, parent_id):
        """Return the VHF channels of all call-in points of an object, without duplicates.

        None if the object has no call-in point.
        """
        points = [rec for rec in self.radiocallinpoint if rec.get('ParentId') == parent_id]
        if not points:
            return None
        return list(dict.fromkeys(ch for rec in points for ch in rec.get('VhfChannels') or []))

    def get_openings_for_bridge(self, bridge_id):
        """Return opening records for a bridge/lock, sorted by opening Number."""
        return sorted(
            [o for o in self.openings if o.get('ParentId') == bridge_id],
            key=lambda o: o.get('Number') or 0
        )

    def operatinghours_sort_key(self, operatingRule):
        t = operatingRule.get('From')
        if t is not None:
            if operatingRule.get('IsMonday'):
                t -= 3
            if operatingRule.get('IsSaturday'):
                t += 1
            if operatingRule.get('IsSunday'):
                t += 2
            return t
        return 9999900000

    def get_openingHours(self, openingId):
        openings = self.find_id(self.operatingtimes, openingId)
        openingDescription = '\r\nBedieningstijden\r\n'
        if openings is None:
            return 'Bedieningstijden onbekend.\r\n'
        try:
            for OperatingPeriod in openings.get('OperatingPeriods'):
                note = ''
                if OperatingPeriod.get('Note') is not None and OperatingPeriod.get('Note') != "":
                    note = ' (note: ' + OperatingPeriod.get('Note') + ')'
                openingDescription += 'Periode ' + OperatingPeriod['Start'][2:] + '-' + OperatingPeriod['Start'][:2] + \
                    ' tot ' + OperatingPeriod['End'][2:] + '-' + OperatingPeriod['End'][:2] + note + ':\r\n'

                for OperatingRule in sorted(OperatingPeriod['OperatingRules'], key=self.operatinghours_sort_key):
                    openingDescription += '   ' + format_operating_slot(OperatingRule) + ': '
                    if OperatingRule.get('IsMonday'):
                        openingDescription += 'Ma, '
                    if OperatingRule.get('IsTuesday'):
                        openingDescription += 'Di, '
                    if OperatingRule.get('IsWednesday'):
                        openingDescription += 'Wo, '
                    if OperatingRule.get('IsThursday'):
                        openingDescription += 'Do, '
                    if OperatingRule.get('IsFriday'):
                        openingDescription += 'Vr, '
                    if OperatingRule.get('IsSaturday'):
                        openingDescription += 'Za, '
                    if OperatingRule.get('IsSunday'):
                        openingDescription += 'Zo, '
                    if OperatingRule.get('IsHoliday'):
                        openingDescription += 'incl. feestdagen.'
                    else:
                        openingDescription += 'excl. feestdagen.'
                    if OperatingRule.get('Note') is not None:
                        openingDescription += ' ' + OperatingRule.get('Note')
                    openingDescription += '\r\n'
            if openings.get('Note') is not None:
                openingDescription += '\r\nNote: ' + openings.get('Note')
            return openingDescription
        except Exception as err:
            print(f'Warning: could not create opening hours for entry {openingId}. Error: {err}')
            return 'Bedieningstijden onbekend.\r\n'
        return 'Bedieningstijden onbekend.\r\n'
    


    def create_header(self, region, geotype):
        gpx = create_GPXheader()
        description = region['name']
        if geotype == 'lock':
            gpx.name = region['name'] + ' Sluizen'
            description += ' sluis informatie'
        elif geotype == 'touristharbour':
            gpx.name = region['name'] + ' Jachthavens'
            description += ' jachthaven informatie'
        else:
            gpx.name = region['name'] + ' Bruggen'
            description += ' bruggen informatie'
        if region.get('country') is None or region.get('country') == 'NL':
            description += ' incl. openings tijden'
        gpx.description = description + ' based on RWS information'
        return gpx

    def create_bridgeGPX(self, region, geotype, extraInfoInName=False):

        # adjust to OpenCPN Scale (at which scale this is visible) disable if not needed
        _UseScale = True
        _ScaleMin = 160000

        gpx = self.create_header(region, geotype)
        if _UseScale:
            root = create_GPX_namespace(gpx, _ScaleMin)

        for geo_object in sorted(self.bridges, key=lambda r: r.get('Id')):
            gpx_wps = gpxpy.gpx.GPXWaypoint()
            # pnt = bridge["Geometry"].replace("POINT (", "").replace(")", "").split(" ")
            pnt = add_coordinate(gpx_wps, geo_object["Geometry"])
            name = geo_object["Name"]
            radio_record = geo_object
            if _UseScale:
                gpx_wps.extensions.append(root)
            description = []
            fairway_id = geo_object.get('FairwayId')
            if fairway_id is not None:
                fairway = self.find_id(self.fairway, fairway_id)
                if fairway is not None:
                    description.append('Locatie: %s' % fairway.get('Name'))
            if geotype == 'lock':
                gpx_wps.symbol = "Symbol-Spot-Magenta"
            elif 'harbour' in geotype:
                vinHarbour = find_related(geo_object, self.related, 'VinHarbourId')
                nwbHarbour = find_related(geo_object, self.related, 'NwbHarbourId')
                berth = find_related(geo_object, self.related, 'BerthId')
                harbour = vinHarbour
                if nwbHarbour is not None:
                    harbour = nwbHarbour
                elif berth is not None:
                    harbour = berth
                if harbour is not None:
                    name = harbour["Name"]
                    pnt = add_coordinate(gpx_wps, harbour["Geometry"])
                    radio_record = harbour
                    if harbour.get('Note') is not None:
                        description.append('Opmerking      : %s' % harbour.get('Note'))
                else:
                    if debugging:
                        print('harbourtype not processed %s - id %s : %s' %
                              (geotype, geo_object["Id"], geo_object["Name"]))
                gpx_wps.symbol = "Anchor"
                short_stay_places = geo_object.get('ShortStayPlaces')
                if (short_stay_places) is not None:
                    description.append('Passanten plaatsen: %d' % short_stay_places)
                long_stay_places = geo_object.get('LongStayPlaces')
                if (long_stay_places) is not None:
                    description.append('Vaste ligplaatsen: %d' % long_stay_places)
                if geo_object.get('SuppliesFuel') is True:
                    description.append('Tankstation:      : Ja')
                else:
                    description.append('Tankstation:      : Nee')
            elif geotype == 'bridge':
                if geo_object.get('CanOpen') is True:
                    description.append('Type:    Bedienbare Brug')
                    gpx_wps.symbol = "Landmarks-Bridge2"
                else:
                    description.append('Type:    Vaste Brug')
                    gpx_wps.symbol = "Landmarks-Bridge1"
            else:
                gpx_wps.symbol = "Circle"
            vhf_channels = self.get_vhf_channels(radio_record.get('Id'))
            if vhf_channels is not None:
                description.append('VHF:     ' + ','.join(vhf_channels))
            if geo_object.get('PhoneNumber') is not None:
                description.append('Contact PhoneNumber:' + geo_object.get('PhoneNumber'))
            administration = find_related(geo_object, self.related, 'AdministrationId')
            if administration is not None and administration.get('PhoneNumber') is not None:
                description.append('PhoneNumber: %s' % administration.get('PhoneNumber'))
            if geotype == 'bridge':
                bridge_openings = self.get_openings_for_bridge(geo_object['Id'])
                for op in bridge_openings:
                    description.append('Opening %d: %s' % (op.get('Number', 1), format_opening_dim(op)))
            if geo_object.get('OperatingTimesId') is not None:
                openingHours = self.get_openingHours(geo_object.get('OperatingTimesId'))
                description.append(openingHours)
            link_type = str(geo_object['GeoType']).upper()
            if 'HARBOUR' in link_type:
                link_type = 'shipstation'
            gpx_wps.link = 'https://vaarweginformatie.nl/frp/main/#/geo/detail/' + link_type + '/' + \
                str(geo_object["Id"])
            gpx_wps.link_text = name + ' online info'
            if extraInfoInName and geotype == 'bridge':
                name_lines = [name]
                vhf_str = ','.join(vhf_channels or [])
                phone_str = geo_object.get('PhoneNumber') or \
                    (administration.get('PhoneNumber') if administration is not None else None) or ''
                contact_str = vhf_str if vhf_str else phone_str
                if contact_str:
                    name_lines[0] = name + ' [' + contact_str + ']'
                for op in bridge_openings:
                    name_lines.append(format_opening_dim(op))
                gpx_wps.name = '\n'.join(name_lines)
            else:
                gpx_wps.name = name
            gpx_wps.description = '\r\n'.join(description)
            country = region.get('country')
            foreign_code = geo_object.get('ForeignCode')
            if foreign_code is not None:
                foreign_code = foreign_code[:2]
                if foreign_code == '65':  # hack as no country
                    foreign_code = 'BE'
            else:
                foreign_code = 'NL'
            if country is not None:
                if country == foreign_code:
                    gpx.waypoints.append(gpx_wps)
            else:
                from_Coord = region['from']
                to_Coord = region['to']
                if float(pnt[1]) > from_Coord[0] and float(pnt[0]) > from_Coord[1] and\
                   float(pnt[1]) < to_Coord[0] and float(pnt[0]) < to_Coord[1]:
                    gpx.waypoints.append(gpx_wps)
        return gpx


class RadioInfo:
    """Create VHF radion station waypoints."""

    def __init__(self, radiocallinpoint, related=[]):
        self.radiocallinpoint = radiocallinpoint
        self.related = related

    def create_radioGPX(self, region, channelVHFonly=True):
        _UseScale = True
        _ScaleMin = 100000

        gpx = create_GPXheader()
        if _UseScale:
            root = create_GPX_namespace(gpx, _ScaleMin)

        gpx.name = region['name'] + ' Marifoon meldpunten'
        description = region['name'] + ' Marifoon meldpunten'
        if channelVHFonly:
            description += ' with VHF channel in name'
        gpx.description = description + ' based on RWS data'

        for radio in sorted(self.radiocallinpoint, key=lambda r: r.get('Id')):
            gpx_wps = gpxpy.gpx.GPXWaypoint()
            pnt = add_coordinate(gpx_wps, radio["Geometry"])
            related_geo = find_related(radio.get('ParentId'), self.related, radio.get('ParentGeoType'))
            foreign_code = None
            if related_geo is not None:
                name = 'Meldpunt %s' % related_geo.get("Name")
                foreign_code = related_geo.get('ForeignCode')
            else:
                name = radio["Name"]
                print('Warning: geoType %s not found for radiocallinpoint %s' % (radio.get('ParentGeoType'), radio.get('Id')))
            if channelVHFonly:
                gpx_wps.name = 'VHF ' + ','.join(radio.get('VhfChannels') or [])
            else:
                gpx_wps.name = name
            gpx_wps.link = 'https://vaarweginformatie.nl/frp/main/#/geo/detail/' + \
                (radio.get('ParentGeoType') or '').upper() + '/' + str(radio['ParentId'])
            gpx_wps.link_text = name + ' online info'
            if _UseScale:
                gpx_wps.extensions.append(root)
            description = []
            gpx_wps.symbol = "Info-Info"
            description.append('Naam:         ' + name)
            description.append('VHF:          ' + ','.join(radio.get('VhfChannels') or []))
            if radio.get('RadioStatus') is not None:
                description.append('RadioStatus: ' + radio['RadioStatus'])
                gpx_wps.symbol = "Symbol-Exclamation-Blue"
            description.append('RadioTraffic: ' + (radio.get('RadioTraffic') or ''))
            if related_geo is not None and related_geo.get('Note') is not None:
                description.append('Opmerking: %s' % related_geo.get('Note'))
            gpx_wps.description = '\r\n'.join(description)
            country = region.get('country')

            if foreign_code is not None:
                foreign_code = foreign_code[:2]
                if foreign_code == '65':  # hack as no country
                    foreign_code = 'BE'
            else:
                foreign_code = 'NL'
            if country is not None:
                if country == foreign_code:
                    gpx.waypoints.append(gpx_wps)
            else:
                from_Coord = region['from']
                to_Coord = region['to']
                if float(pnt[1]) > from_Coord[0] and float(pnt[0]) > from_Coord[1] and\
                   float(pnt[1]) < to_Coord[0] and float(pnt[0]) < to_Coord[1]:
                    gpx.waypoints.append(gpx_wps)
        return gpx


def format_operating_slot(rule):
    """Format times and meaning of an operating rule, e.g. '09:00 - 16:00 (Alleen op afroep)'.

    An unknown recommendation code is printed as it is.
    """
    code = rule.get('Recommendation')
    meaning = RECOMMENDATIONS.get(code, code)
    if rule.get('From') is None or rule.get('To') is None or rule['From'] <= 0:
        return meaning or 'Gesloten'
    start, end = (datetime.datetime.fromtimestamp(rule[key] / 1000.0, tz=DUTCH_TIME).strftime('%H:%M')
                  for key in ('From', 'To'))
    if code == 'GEEN' and start == '00:00' and end in ('23:59', '00:00'):
        return meaning  # no service all day, times would read as open
    return f'{start} - {end}' + (f' ({meaning})' if meaning else '')


def format_opening_dim(opening):
    """Format opening dimensions as e.g. 'Vast H2.4 W10' or 'BB H0.9 W4.5'"""
    type_label = 'Vast' if opening.get('Type') == 'VST' else 'BB'
    h = opening.get('HeightClosed')
    w = opening.get('Width')
    # round down so the clearance is never overstated
    h_str = f'{math.floor(h * 10 + 1e-9) / 10:.1f}' if h is not None else '?'
    if w is not None:
        # round down so the opening is never overstated
        w_str = f'{math.floor(w * 10 + 1e-9) / 10:.1f}' if w < 5 else f'{math.floor(w + 1e-9):.0f}'
    else:
        w_str = '?'
    return f'{type_label} H{h_str} W{w_str}'


def add_coordinate(gpx_wp, location: str):
    pnt = re.search(r"\(+(.*)\)", location).group(1)
    pnt = pnt.split(',')[0].split(" ")
    gpx_wp.longitude = pnt[0]
    gpx_wp.latitude = pnt[1]
    return pnt


def find_related(data, related_data, id_type: str):
    if data is None or id_type is None:
        return None
    if isinstance(data, str) or isinstance(data, int):
        id = data
    else:
        id = data.get(id_type)
    if id_type[-2:] == 'Id':
        related_data_type = id_type[:-2]
    else:
        related_data_type = id_type
    related_data_type = related_data_type.lower()
    if id is not None:
        for related in related_data:
            if related.get(related_data_type) is not None:
                for rec in related[related_data_type]:
                    if rec.get('Id') == id:
                        return rec
    return None


def create_GPXheader():
    gpx = gpxpy.gpx.GPX()
    gpx.creator = 'vwi_waypoints_generator.py -- https://github.com/marcelrv/OpenCPN-Waypoints'
    gpx.author_name = 'Marcel Verpaalen'
    gpx.copyright_year = '2022'
    gpx.copyright_license = 'CC BY-NC-SA 4.0'
    #gpx.time = datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc)
    gpx.time = datetime.datetime.now(datetime.UTC)
    return gpx


def create_GPX_namespace(gpx, ScaleMin):
    # adjust to OpenCPN Scale (at which scale this is visible) disable if not needed
    _UseScale = True
    _ScaleMin = ScaleMin

    # definition of extension
    namespace = '{opencpn}'

    # create extension element
    root = mod_etree.Element(namespace + 'scale_min_max')
    root.attrib['UseScale'] = str(_UseScale)
    root.attrib['ScaleMin'] = str(_ScaleMin)
    root.attrib['ScaleMax'] = "0"

    # add extension to header
    if _UseScale:
        nsmap = {namespace[1:-1]: 'http://www.opencpn.org'}
        gpx.nsmap = nsmap
    return root


def download_geo_data(geotype, geogeneration):
    download_done = False
    result = []
    counter = 0
    # Errors are deliberately not caught: a partial download must abort the run
    # so neither the cache nor lastPublication.json records incomplete data.
    while not download_done:
        url = baseURL + str(geogeneration) + '/' + geotype + \
            '?offset=' + str(counter) + '&count=100'
        # access JSOn content
        jsonResponse = get_json(url)

        if debugging:
            print("Downloading JSON response for " + url)
            print(json.dumps(jsonResponse, indent=2))

        result.extend(jsonResponse['Result'])
        print(f"Processed {counter} of {str(jsonResponse['TotalCount'])} from {url}")
        counter = counter + jsonResponse['Count']
        if (counter >= jsonResponse['TotalCount']):
            download_done = True
    return result


def saveJson(filename, data):
    content = json.dumps(data, indent=2)
    tmp = filename + '.tmp'
    with open(tmp, "w") as f:
        f.write(content)
    os.replace(tmp, filename)
    print("Saved to %s" % filename)


def readJson(filename):
    with open(filename) as f:
        return json.load(f)


def readJsonOrEmpty(filename):
    """Read a JSON file, returning an empty dict if the file does not exist."""
    if not os.path.exists(filename):
        return {}
    with open(filename) as f:
        return json.load(f)


def saveGPX(gpx, name):
    if debugging:
        print('Created GPX:', gpx.to_xml())
    waypoints = len(gpx.waypoints)
    if waypoints == 0:
        print(f'GPX with {str(waypoints)} waypoints SKIPPED: {name}')
        return
    fn = name + '.gpx'
    content = gpx.to_xml()
    tmp = fn + '.tmp'
    with open(tmp, "w", encoding='utf-8') as f:
        f.write(content)
    os.replace(tmp, fn)
    print(f'GPX with {str(waypoints)} points exported to {fn}')


if __name__ == "__main__":

    os.makedirs(workingFolder, exist_ok=True)

    geoInfo = get_json(baseURL + 'geogeneration')

    def cache_path(geotype):
        # keyed by geogeneration so a cache from an older generation is never reused
        return workingFolder + geotype + '-' + str(geoInfo['GeoGeneration']) + 'Download.json'

    print(f"Latest geoinfomation: {json.dumps(geoInfo,indent=2)}")
    publication_date = datetime.datetime.strptime(
        geoInfo['PublicationDate'], "%Y-%m-%dT%H:%M:%S.%fZ")

    last_publication_filename = 'lastPublication.json'

    if readJsonOrEmpty(last_publication_filename).get('GeoGeneration') == geoInfo.get('GeoGeneration'):
        if len(sys.argv) < 2:
            print('Already up-to-date. Skipping update. Note: To force an update provide any command line argument.')
            exit()
    print('Already up-to-date. Forcing update due to command line argument provided.')

#    download all available info instead of required only
    geotypes = get_json(baseURL + 'geotype')
    print(f"Available geotypes:\r\n {json.dumps(geotypes,indent=2)}")
    # comment below line to download all geotypes
    geotypes = ['bridge', 'operatingtimes', 'radiocallinpoint', 'lock',
                'fairway', 'vinharbour', 'nwbharbour', 'berth', 'vtssector',
                'touristharbour', 'exceptionalnavigationalstructure',
                'administration', 'opening']

    for geotype in geotypes:
        fn = cache_path(geotype)
        if not os.path.exists(fn) or (time.time() - os.path.getmtime(fn)) > max_age:
            res = download_geo_data(geotype, geoInfo['GeoGeneration'])
            saveJson(fn, res)
        else:
            print(
                f'Reusing existing {fn} which is {int((time.time() -  os.path.getmtime(fn))/3600)} hours old')

    bridges = readJson(cache_path('bridge'))
    locks = readJson(cache_path('lock'))
    operatingtimes = readJson(cache_path('operatingtimes'))
    openings = readJson(cache_path('opening'))
    radiocallinpoint = readJson(cache_path('radiocallinpoint'))
    fairway = readJson(cache_path('fairway'))
    touristharbour = readJson(cache_path('touristharbour'))
    related = [{'bridge': bridges}, {'lock': locks}]
    related.append({'vinharbour': readJson(cache_path('vinharbour'))})
    related.append({'nwbharbour': readJson(cache_path('nwbharbour'))})
    related.append({'berth': readJson(cache_path('berth'))})
    related.append({'vtssector': readJson(cache_path('vtssector'))})
    related.append({'exceptionalnavigationalstructure': readJson(
        cache_path('exceptionalnavigationalstructure'))})
    related.append({'administration': readJson(cache_path('administration'))})

    countries = ['NL']
    for bridge in bridges:
        fc = bridge.get('ForeignCode')
        if fc is not None:
            if fc[: 2] not in countries:
                countries.append(fc[: 2])
    print(f'Available countries in the database: {countries}')

    # create precooked regions and add an entry for each country found.
    regions = [{'name': 'Friesland', 'from': [52.774726, 5.340259], 'to': [53.447370, 6.372974]},
               {'name': 'Holland', 'from': [51.85, 3.20], 'to': [53.20, 5.30]},
               {'name': 'Zeeland', 'from': [51.20, 3.20], 'to': [51.85, 5.00]}
               ]
    for country in countries:
        regions.append({'name': country, 'country': country})

    # create bridge files
    bridgeInfo = BridgeInfo(bridges, operatingtimes, radiocallinpoint, fairway, related=related, openings=openings)
    for region in regions:
        gpx = bridgeInfo.create_bridgeGPX(region, 'bridge')
        gpx.time = publication_date
        name = region['name'] + "-Bruggen"
        saveGPX(gpx, name)
        gpx = bridgeInfo.create_bridgeGPX(region, 'bridge', extraInfoInName=True)
        gpx.time = publication_date
        name = region['name'] + "-Bruggen-ExtraInfoInName"
        saveGPX(gpx, name)

    # create locks files
    bridgeInfo = BridgeInfo(locks, operatingtimes, radiocallinpoint, fairway, related=related)
    for region in regions:
        gpx = bridgeInfo.create_bridgeGPX(region, 'lock')
        gpx.time = publication_date
        name = region['name'] + "-Sluizen"
        saveGPX(gpx, name)

    # create harbours files (touristharbours only)
    bridgeInfo = BridgeInfo(touristharbour, operatingtimes, radiocallinpoint,
                            fairway, related)
    for region in regions:
        gpx = bridgeInfo.create_bridgeGPX(region, 'touristharbour')
        gpx.time = publication_date
        name = region['name'] + "-Jachthavens"
        saveGPX(gpx, name)

    # create radio VHF files
    radioInfo = RadioInfo(radiocallinpoint, related)
    for region in regions:
        gpx = radioInfo.create_radioGPX(region, channelVHFonly=True)
        gpx.time = publication_date
        name = region['name'] + "-MarifoonPunten-VHFinName"
        saveGPX(gpx, name)
        gpx = radioInfo.create_radioGPX(region, channelVHFonly=False)
        gpx.time = publication_date
        name = region['name'] + "-MarifoonPunten"
        saveGPX(gpx, name)

    # if we reach here we expect all went fine and we have an update
    saveJson(last_publication_filename, geoInfo)
