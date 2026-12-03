class PatientStatus:
  YES = 1
  NO = 0
  UNKNOWN = -1
  NA = -2
  UNSET = -3
  """
  YES: documented positive result
  NO: documented negative result
  UNKNOWN: undocumented or failed procedure
  NA: not applicable
  """
  def __init__(self, status=UNSET):
    self.set(status)
    return None
  def set(self, status: int | float):
    if (status in [PatientStatus.YES, PatientStatus.NO, PatientStatus.UNKNOWN, PatientStatus.NA, PatientStatus.UNSET]) or (isinstance(status, (int, float)) and status>0):
      self.__status = status
      return self
    raise ValueError(f"Patient status must be a non-negative number or one of PatientStatus.YES, PatientStatus.NO, PatientStatus.UNKNOWN, PatientStatus.NA, PatientStatus.UNSET. You passed in {status}.")
  def is_known(self):
    return self() >= 0
  def is_yes(self):
    return self() == PatientStatus.YES
  def is_no(self):
    return self() == PatientStatus.NO
  def is_unknown(self):
    return self() == PatientStatus.UNKNOWN
  def is_na(self):
    return self() == PatientStatus.NA
  def is_unset(self):
    return self() == PatientStatus.UNSET
  def is_positive(self):
    status = self()
    return isinstance(status, (int, float)) and status>0
  def __str__(self):
    status = self()
    if status == PatientStatus.YES:
      return "YES"
    if status == PatientStatus.NO:
      return "NO"
    if status == PatientStatus.UNKNOWN:
      return "UNKNOWN"
    if status == PatientStatus.NA:
      return "NA"
    if status == PatientStatus.UNSET:
      return "UNSET"
    return f"Number({status})"
  def __call__(self):
    if self.__status is not None:
      return self.__status
    return PatientStatus.UNSET

class Patient:
  def __init__(
    self,
    has_dist_met:PatientStatus=PatientStatus(),
    dist_met_path_confirmed:PatientStatus=PatientStatus(),
    has_in_transit_met:PatientStatus=PatientStatus(),
    in_transit_met_path_confirmed:PatientStatus=PatientStatus(),
    slnb_performed_success:PatientStatus=PatientStatus(),
    slnb_pos:PatientStatus=PatientStatus(),
    lnd_performed_success:PatientStatus=PatientStatus(),
    lnd_pos:PatientStatus=PatientStatus(),
    other_ln_bx_performed_success:PatientStatus=PatientStatus(),
    other_ln_bx_pos:PatientStatus=PatientStatus(),
    has_known_primary:PatientStatus=PatientStatus(),
    image_ln_pos:PatientStatus=PatientStatus(),
    palp_ln_pos:PatientStatus=PatientStatus(),
    deep_penetration:PatientStatus=PatientStatus(),
    primary_size:PatientStatus=PatientStatus(),
  ):
    self.has_dist_met=has_dist_met
    self.dist_met_path_confirmed=dist_met_path_confirmed
    self.has_in_transit_met=has_in_transit_met
    self.in_transit_met_path_confirmed=in_transit_met_path_confirmed
    self.slnb_performed_success=slnb_performed_success
    self.slnb_pos=slnb_pos
    self.lnd_performed_success=lnd_performed_success
    self.lnd_pos=lnd_pos
    self.other_ln_bx_performed_success=other_ln_bx_performed_success
    self.other_ln_bx_pos=other_ln_bx_pos
    self.has_known_primary=has_known_primary
    self.image_ln_pos=image_ln_pos
    self.palp_ln_pos=palp_ln_pos
    self.deep_penetration=deep_penetration
    self.primary_size=primary_size

  def decide_dist_met(self):
    return self.has_dist_met.is_yes()
  def decide_dist_met_path(self):
    return self.dist_met_path_confirmed.is_yes()
  def decide_in_transit_met(self):
    return self.has_in_transit_met.is_yes()
  def decide_in_transit_met_path(self):
    return self.in_transit_met_path_confirmed.is_yes()
  def decide_ln_path(self):
    return self.slnb_pos.is_positive() or self.lnd_pos.is_positive() or self.other_ln_bx_pos.is_positive()
  def decide_ln_eval_performed_success_or_unknown_primary(self):
    return self.slnb_performed_success.is_yes() or self.lnd_performed_success.is_yes() or self.other_ln_bx_performed_success.is_yes() or (not self.has_known_primary.is_yes())
  def decide_ln_path_or_unknown_primary(self):
    return self.decide_ln_path() or (not self.has_known_primary.is_yes())
  def decide_clinically_pos_ln(self):
    return self.image_ln_pos.is_yes() or self.palp_ln_pos.is_yes()
  def decide_unknown_primary(self):
    return not self.has_known_primary.is_yes()
  def decide_local_invasion(self):
    return self.deep_penetration.is_yes()
  def decide_primary_strictly_larger_than_2cm(self):
    return self.primary_size.is_positive() and self.primary_size() > 2

  def validate(self):
    res = True
    problems = []
    if self.dist_met_path_confirmed.is_yes() and (not self.has_dist_met.is_yes()):
      res = False
      problems.append(f"""If distant metastasis has been pathologically confirmed, the patient should have distant metastasis recorded.
  -- dist_met_path_confirmed = {str(self.dist_met_path_confirmed)} | expected: YES
  -- has_dist_met = {str(self.has_dist_met)} | expected: YES""")
    if self.in_transit_met_path_confirmed.is_yes() and (not self.has_in_transit_met.is_yes()):
      res = False
      problems.append(f"""If in-transit metastasis has been pathologically confirmed, the patient should have in-transit metastasis recorded.
  -- in_transit_met_path_confirmed = {str(self.in_transit_met_path_confirmed)} | expected: YES
  -- has_in_transit_met = {str(self.has_in_transit_met)} | expected: YES""")
    if self.slnb_pos.is_known() and (not self.slnb_performed_success.is_yes()):
      res = False
      problems.append(f"""If SLNB result is known, the patient should have SLNB successfully performed.
  -- slnb_pos = {str(self.slnb_pos)} | expected: YES or NO
  -- slnb_performed_success = {str(self.slnb_performed_success)} | expected: YES""")
    if self.lnd_pos.is_known() and (not self.lnd_performed_success.is_yes()):
      res = False
      problems.append(f"""If LND result is known, the patient should have LND successfully performed.
  -- lnd_pos = {str(self.lnd_pos)} | expected: YES or NO
  -- lnd_performed_success = {str(self.lnd_performed_success)} | expected: YES""")
    if self.other_ln_bx_pos.is_known() and (not self.other_ln_bx_performed_success.is_yes()):
      res = False
      problems.append(f"""If lymph node biopsy result is known, the patient should have lymph node biopsy successfully performed.
  -- other_ln_bx_pos = {str(self.other_ln_bx_pos)} | expected: YES or NO
  -- other_ln_bx_performed_success = {str(self.other_ln_bx_performed_success)} | expected: YES""")
    if not (self.has_known_primary.is_yes() or self.has_known_primary.is_no() or self.has_known_primary.is_unknown()):
      res = False
      problems.append(f"""A patient's primary site should never be NA.
  -- has_known_primary = {str(self.has_known_primary)} | expected: YES or NO or UNKNOWN
  """)
    if (self.has_known_primary.is_no() or self.has_known_primary.is_unknown()) and (not (self.primary_size.is_na() or self.primary_size.is_unknown())):
      res = False
      problems.append(f"""If unknown primary, primary size should be UNKNOWN or NA.
  -- has_known_primary = {str(self.has_known_primary)} | expected: NO or UNKNOWN
  -- primary_size = {str(self.primary_size)} | expected: UNKNOWN or NA
  """)

    return res, "\n".join([f"{i+1}. {msg}" for i, msg in enumerate(problems)])