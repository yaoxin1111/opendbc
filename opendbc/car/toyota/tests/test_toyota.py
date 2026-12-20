import unittest

from opendbc.can import CANPacker
from opendbc.car import Bus, CanData, DT_CTRL, structs
from opendbc.car.structs import CarParams
from opendbc.car.fw_versions import build_fw_dict
from opendbc.car.toyota import toyotacan
from opendbc.car.toyota.carcontroller import get_long_tune
from opendbc.car.toyota.fingerprints import FW_VERSIONS
from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, DBC, STATIC_DSU_MSGS, CarControllerParams, ToyotaFlags, ToyotaSafetyFlags, FW_QUERY_CONFIG, PLATFORM_CODE_ECUS, \
                                                  FUZZY_EXCLUDED_PLATFORMS, get_platform_codes, match_fw_to_car_fuzzy
from opendbc.testing import fuzzy_test

Ecu = CarParams.Ecu


def check_fw_version(fw_version: bytes) -> bool:
  # TODO: just use the FW patterns, need to support all chunks
  return b'?' not in fw_version and b'!' not in fw_version


def cars_with(flags):
  return {c for c in CAR if c.config.flags & flags}


class TestToyotaInterfaces(unittest.TestCase):
  def test_car_flags(self):
    # Angle and radar-ACC cars are always TSS2 cars
    assert not (cars_with(ToyotaFlags.ANGLE_CONTROL | ToyotaFlags.RADAR_ACC) - cars_with(ToyotaFlags.TSS2))

  def test_lta_platforms(self):
    # At this time, only RAV4 2023 is expected to use LTA/angle control
    assert cars_with(ToyotaFlags.ANGLE_CONTROL) == {CAR.TOYOTA_RAV4_TSS2_2023}

  def test_tss2_dbc(self):
    # We make some assumptions about TSS2 platforms,
    # like looking up certain signals only in this DBC
    for car_model in CAR:
      if car_model.config.flags & ToyotaFlags.TSS2 and not (car_model.config.flags & ToyotaFlags.SECOC):
        assert DBC[car_model][Bus.pt] == "toyota_nodsu_pt_generated"

  def test_essential_ecus(self):
    # Asserts standard ECUs exist for each platform
    common_ecus = {Ecu.fwdRadar, Ecu.fwdCamera}
    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        present_ecus = {ecu[0] for ecu in ecus}
        missing_ecus = common_ecus - present_ecus
        assert len(missing_ecus) == 0

        # Some exceptions for other common ECUs
        if car_model not in (CAR.TOYOTA_ALPHARD_TSS2,):
          assert Ecu.abs in present_ecus

        if car_model not in (CAR.TOYOTA_MIRAI,):
          assert Ecu.engine in present_ecus

        if car_model not in (CAR.TOYOTA_PRIUS_V, CAR.LEXUS_CTH):
          assert Ecu.eps in present_ecus


class TestToyotaFingerprint(unittest.TestCase):
  def test_non_essential_ecus(self):
    # Ensures only the cars that have multiple engine ECUs are in the engine non-essential ECU list
    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        engine_ecus = {ecu for ecu in ecus if ecu[0] == Ecu.engine}
        assert (len(engine_ecus) > 1) == (car_model in FW_QUERY_CONFIG.non_essential_ecus[Ecu.engine]), \
          f"Car model unexpectedly {'not ' if len(engine_ecus) > 1 else ''}in non-essential list"

  def test_valid_fw_versions(self):
    # Asserts all FW versions are valid
    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        for fws in ecus.values():
          for fw in fws:
            assert check_fw_version(fw), fw

  # Tests for part numbers, platform codes, and sub-versions which Toyota will use to fuzzy
  # fingerprint in the absence of full FW matches:
  @fuzzy_test(max_examples=100)
  def test_platform_codes_fuzzy_fw(self, fuzzy):
    get_platform_codes(fuzzy.list(fuzzy.binary))

  def test_platform_code_ecus_available(self):
    # Asserts ECU keys essential for fuzzy fingerprinting are available on all platforms
    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        for platform_code_ecu in PLATFORM_CODE_ECUS:
          if platform_code_ecu == Ecu.eps and car_model in (CAR.TOYOTA_PRIUS_V, CAR.LEXUS_CTH,):
            continue
          if platform_code_ecu == Ecu.abs and car_model in (CAR.TOYOTA_ALPHARD_TSS2,):
            continue
          assert platform_code_ecu in [e[0] for e in ecus]

  def test_fw_format(self):
    # Asserts:
    # - every supported ECU FW version returns one platform code
    # - every supported ECU FW version has a part number
    # - expected parsing of ECU sub-versions

    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        for ecu, fws in ecus.items():
          if ecu[0] not in PLATFORM_CODE_ECUS:
            continue

          codes = dict()
          for fw in fws:
            result = get_platform_codes([fw])
            # Check only one platform code and sub-version
            assert 1 == len(result), f"Unable to parse FW: {fw}"
            assert 1 == len(list(result.values())[0]), f"Unable to parse FW: {fw}"
            codes |= result

          # Toyota places the ECU part number in their FW versions, assert all parsable
          # Note that there is only one unique part number per ECU across the fleet, so this
          # is not important for identification, just a sanity check.
          assert all(code.count(b"-") > 1 for code in codes), f"FW does not have part number: {fw} {codes}"

  def test_platform_codes_spot_check(self):
    # Asserts basic platform code parsing behavior for a few cases
    results = get_platform_codes([
      b"F152607140\x00\x00\x00\x00\x00\x00",
      b"F152607171\x00\x00\x00\x00\x00\x00",
      b"F152607110\x00\x00\x00\x00\x00\x00",
      b"F152607180\x00\x00\x00\x00\x00\x00",
    ])
    assert results == {b"F1526-07-1": {b"10", b"40", b"71", b"80"}}

    results = get_platform_codes([
      b"\x028646F4104100\x00\x00\x00\x008646G5301200\x00\x00\x00\x00",
      b"\x028646F4104100\x00\x00\x00\x008646G3304000\x00\x00\x00\x00",
    ])
    assert results == {b"8646F-41-04": {b"100"}}

    # Short version has no part number
    results = get_platform_codes([
      b"\x0235870000\x00\x00\x00\x00\x00\x00\x00\x00A0202000\x00\x00\x00\x00\x00\x00\x00\x00",
      b"\x0235883000\x00\x00\x00\x00\x00\x00\x00\x00A0202000\x00\x00\x00\x00\x00\x00\x00\x00",
    ])
    assert results == {b"58-70": {b"000"}, b"58-83": {b"000"}}

    results = get_platform_codes([
      b"F152607110\x00\x00\x00\x00\x00\x00",
      b"F152607140\x00\x00\x00\x00\x00\x00",
      b"\x028646F4104100\x00\x00\x00\x008646G5301200\x00\x00\x00\x00",
      b"\x0235879000\x00\x00\x00\x00\x00\x00\x00\x00A4701000\x00\x00\x00\x00\x00\x00\x00\x00",
    ])
    assert results == {b"F1526-07-1": {b"10", b"40"}, b"8646F-41-04": {b"100"}, b"58-79": {b"000"}}

  def test_fuzzy_excluded_platforms(self):
    # Asserts a list of platforms that will not fuzzy fingerprint with platform codes due to them being shared.
    platforms_with_shared_codes = set()
    for platform, fw_by_addr in FW_VERSIONS.items():
      car_fw = []
      for ecu, fw_versions in fw_by_addr.items():
        ecu_name, addr, sub_addr = ecu
        for fw in fw_versions:
          car_fw.append(CarParams.CarFw(ecu=ecu_name, fwVersion=fw, address=addr,
                                        subAddress=0 if sub_addr is None else sub_addr))

      CP = CarParams(carFw=car_fw)
      matches = match_fw_to_car_fuzzy(build_fw_dict(CP.carFw), CP.carVin, FW_VERSIONS)
      if len(matches) == 1:
        assert list(matches)[0] == platform
      else:
        # If a platform has multiple matches, add it and its matches
        platforms_with_shared_codes |= {str(platform), *matches}

    assert platforms_with_shared_codes == FUZZY_EXCLUDED_PLATFORMS, (len(platforms_with_shared_codes), len(FW_VERSIONS))


class TestToyotaUnpluggedDSU(unittest.TestCase):
  @staticmethod
  def _make_car_fw(include_dsu: bool):
    ecus = [
      (Ecu.eps, 0x7a1, 0),
      (Ecu.abs, 0x7b0, 0),
      (Ecu.fwdRadar, 0x750, 0xf),
      (Ecu.fwdCamera, 0x750, 0x6d),
      (Ecu.engine, 0x700, 0),
      (Ecu.hybrid, 0x7e2, 0),
    ]
    if include_dsu:
      ecus.append((Ecu.dsu, 0x791, 0))
    return [CarParams.CarFw(ecu=ecu, address=addr, subAddress=sub_addr, fwVersion=b"") for ecu, addr, sub_addr in ecus]

  @staticmethod
  def _empty_fingerprints():
    return {bus: {} for bus in range(7)}

  @staticmethod
  def _make_prius_can_frames(packer: CANPacker, include_pre_collision: bool):
    pt_msgs = [
      packer.make_can_msg("VSC1S07", 0, {}),
      packer.make_can_msg("BODY_CONTROL_STATE", 0, {}),
      packer.make_can_msg("BODY_CONTROL_STATE_2", 0, {}),
      packer.make_can_msg("BRAKE_MODULE", 0, {}),
      packer.make_can_msg("ESP_CONTROL", 0, {}),
      packer.make_can_msg("PCM_CRUISE", 0, {"GAS_RELEASED": 1}),
      packer.make_can_msg("PCM_CRUISE_2", 0, {}),
      packer.make_can_msg("PCM_CRUISE_SM", 0, {}),
      packer.make_can_msg("GEAR_PACKET", 0, {}),
      packer.make_can_msg("WHEEL_SPEEDS", 0, {}),
      packer.make_can_msg("STEER_ANGLE_SENSOR", 0, {}),
      packer.make_can_msg("STEER_TORQUE_SENSOR", 0, {"STEER_ANGLE_INITIALIZING": 0}),
      packer.make_can_msg("BLINKERS_STATE", 0, {}),
      packer.make_can_msg("EPS_STATUS", 0, {}),
      packer.make_can_msg("LIGHT_STALK", 0, {}),
    ]
    if include_pre_collision:
      pt_msgs.append(packer.make_can_msg("PRE_COLLISION", 0, {}))
    cam_msgs = [
      packer.make_can_msg("LKAS_HUD", 2, {}),
    ]
    return [CanData(addr, dat, bus) for addr, dat, bus in pt_msgs + cam_msgs]

  def test_prius_unplugged_dsu_params(self):
    CP = CarInterface.get_params(CAR.TOYOTA_PRIUS, self._empty_fingerprints(), self._make_car_fw(include_dsu=False),
                                 alpha_long=False, is_release=False, docs=False)
    assert bool(CP.flags & ToyotaFlags.UNPLUGGED_DSU)
    assert CP.openpilotLongitudinalControl
    assert CP.autoResumeSng
    assert (CP.safetyConfigs[0].safetyParam & ToyotaSafetyFlags.STOCK_LONGITUDINAL) == 0
    self.assertAlmostEqual(CP.longitudinalActuatorDelay, 0.05, places=5)
    assert get_long_tune(CP, CarControllerParams(CP))._k_i == ([2., 5.], [0.5, 0.25])

  def test_prius_with_dsu_and_non_dsu_cars(self):
    cp_with_dsu = CarInterface.get_params(CAR.TOYOTA_PRIUS, self._empty_fingerprints(), self._make_car_fw(include_dsu=True),
                                          alpha_long=False, is_release=False, docs=False)
    assert not (cp_with_dsu.flags & ToyotaFlags.UNPLUGGED_DSU)
    assert not cp_with_dsu.openpilotLongitudinalControl
    assert bool(cp_with_dsu.safetyConfigs[0].safetyParam & ToyotaSafetyFlags.STOCK_LONGITUDINAL)

    cp_empty_fw = CarInterface.get_params(CAR.TOYOTA_PRIUS, self._empty_fingerprints(), [],
                                          alpha_long=False, is_release=False, docs=False)
    assert not (cp_empty_fw.flags & ToyotaFlags.UNPLUGGED_DSU)

    for car_model in (CAR.TOYOTA_PRIUS_TSS2, CAR.LEXUS_IS):
      with self.subTest(car_model=car_model.value):
        cp_other = CarInterface.get_params(car_model, self._empty_fingerprints(), self._make_car_fw(include_dsu=False),
                                           alpha_long=False, is_release=False, docs=False)
        assert not (cp_other.flags & ToyotaFlags.UNPLUGGED_DSU)

  def test_prius_unplugged_dsu_carstate_does_not_require_pre_collision(self):
    packer = CANPacker(DBC[CAR.TOYOTA_PRIUS][Bus.pt])
    frames_no_pcs = self._make_prius_can_frames(packer, include_pre_collision=False)

    cp_unplugged = CarInterface.get_params(CAR.TOYOTA_PRIUS, self._empty_fingerprints(), self._make_car_fw(include_dsu=False),
                                           alpha_long=False, is_release=False, docs=False)
    ci_unplugged = CarInterface(cp_unplugged)
    cs = None
    for i in range(5):
      cs = ci_unplugged.update([(i * int(DT_CTRL * 1e9), frames_no_pcs)])
    assert cs is not None
    assert not cs.stockAeb
    assert ci_unplugged.can_parsers[Bus.pt].can_valid
    assert ci_unplugged.can_parsers[Bus.cam].can_valid
    assert 0x283 not in ci_unplugged.can_parsers[Bus.pt].addresses
    assert cs.canValid

    # Contrast: with DSU present (UNPLUGGED_DSU unset), missing PRE_COLLISION invalidates Bus.pt
    cp_with_dsu = CarInterface.get_params(CAR.TOYOTA_PRIUS, self._empty_fingerprints(), self._make_car_fw(include_dsu=True),
                                          alpha_long=False, is_release=False, docs=False)
    ci_with_dsu = CarInterface(cp_with_dsu)
    cs_with_dsu = None
    for i in range(5):
      cs_with_dsu = ci_with_dsu.update([(i * int(DT_CTRL * 1e9), frames_no_pcs)])
    assert cs_with_dsu is not None
    assert 0x283 in ci_with_dsu.can_parsers[Bus.pt].addresses
    assert not ci_with_dsu.can_parsers[Bus.pt].can_valid
    assert not cs_with_dsu.canValid

  def test_prius_unplugged_dsu_carcontroller_emits_static_dsu_msgs_and_fcw(self):
    CP = CarInterface.get_params(CAR.TOYOTA_PRIUS, self._empty_fingerprints(), self._make_car_fw(include_dsu=False),
                                 alpha_long=False, is_release=False, docs=False)
    CI = CarInterface(CP)
    packer = CANPacker(DBC[CAR.TOYOTA_PRIUS][Bus.pt])
    frames = self._make_prius_can_frames(packer, include_pre_collision=False)

    prius_static_msgs = [(addr, bus, fr_step, vl) for addr, cars, bus, fr_step, vl in STATIC_DSU_MSGS if CAR.TOYOTA_PRIUS in cars]
    assert len(prius_static_msgs) == 13

    now_nanos = 0
    CC = structs.CarControl().as_reader()
    for frame in range(100):
      CI.update([(now_nanos, frames)])
      _, can_sends = CI.apply(CC, now_nanos)

      addr_bus = {(m[0], m[2]) for m in can_sends}
      if frame % 3 == 0:
        assert (0x343, 0) in addr_bus, f"missing ACC_CONTROL at frame {frame}"
      if frame == 0:
        assert (0x411, 0) in addr_bus, "missing PCS_HUD (FCW) at frame 0"
      assert (0x750, 0) not in addr_bus, f"unexpected radar tester present at frame {frame}"

      for addr, bus, fr_step, vl in prius_static_msgs:
        if frame % fr_step == 0:
          assert CanData(addr, vl, bus) in can_sends, f"missing static DSU msg {hex(addr)} bus {bus} at frame {frame}"

      now_nanos += int(DT_CTRL * 1e9)

    # Cross-check panda boot keep-alive 0x343 payload against DBC packer
    expected_343 = CanData(0x343, b'\x00\x00\x41\x80\x00\x00\x00\x0f', 0)
    assert toyotacan.create_accel_command(packer, 0, False, False, False, False, 1, False, 0) == expected_343

  def test_prius_unplugged_dsu_messages_allowed_by_toyota_safety(self):
    from opendbc.safety.tests.libsafety import libsafety_py

    CP = CarInterface.get_params(CAR.TOYOTA_PRIUS, self._empty_fingerprints(), self._make_car_fw(include_dsu=False),
                                 alpha_long=False, is_release=False, docs=False)
    safety = libsafety_py.libsafety
    err = safety.set_safety_hooks(CP.safetyConfigs[0].safetyModel.raw, CP.safetyConfigs[0].safetyParam)
    assert err == 0

    prius_static_msgs = [(addr, bus, vl) for addr, cars, bus, _, vl in STATIC_DSU_MSGS if CAR.TOYOTA_PRIUS in cars]
    assert len(prius_static_msgs) == 13
    for addr, bus, vl in prius_static_msgs:
      pkt = libsafety_py.make_CANPacket(addr, bus, vl)
      assert safety.safety_tx_hook(pkt), f"safety_tx_hook rejected static DSU msg {hex(addr)} bus {bus}"

    fcw_pkt = libsafety_py.make_CANPacket(0x411, 0, b'\x00' * 8)
    assert safety.safety_tx_hook(fcw_pkt), "safety_tx_hook rejected PCS_HUD (0x411)"

    acc_pkt = libsafety_py.make_CANPacket(0x343, 0, b'\x00\x00\x41\x80\x00\x00\x00\x0f')
    assert safety.safety_tx_hook(acc_pkt), "safety_tx_hook rejected idle ACC_CONTROL (0x343)"
