/* Native autofocus for the original USB Minolta FS-V4. Included by avision.c.
   The 5400 sweeps its lens while reading a stationary line of film. Its focus
   window uses optical-pixel coordinates, unlike an ordinary SANE window. */
enum {
  FOCUS_DPI = 5400, FOCUS_PIXELS = 1080, FOCUS_STRIDE = 3 * FOCUS_PIXELS,
  FOCUS_RADIUS = 170, FOCUS_POSITIONS = 2 * FOCUS_RADIUS + 1,
  FOCUS_LINES = 344, FOCUS_CHUNK_LINES = 19
};

static SANE_Status
minolta_focus_window (Avision_Scanner *s, unsigned x, unsigned y, SANE_Bool sweep)
{
  struct command_set_window cmd = { 0 };
  struct command_set_window_window win = { 0 };
  const unsigned length = 72; /* FS-V4 window including the vendor extension */
  cmd.opc = AVISION_SCSI_SET_WINDOW;
  set_triple (cmd.transferlen, length);
  set_double (win.header.desclen, 0x0b33);
  set_double (win.descriptor.xres, FOCUS_DPI);
  set_double (win.descriptor.yres, FOCUS_DPI);
  set_quad (win.descriptor.ulx, x);
  set_quad (win.descriptor.uly, y);
  set_quad (win.descriptor.width, FOCUS_PIXELS);
  /* A zero scan length keeps the film at the chosen focus point. */
  win.descriptor.brightness = win.descriptor.threshold = win.descriptor.contrast = 128;
  win.descriptor.image_comp = 5; /* RGB */
  win.descriptor.bpc = 8;
  set_double (win.descriptor.halftone, 0x7f);
  win.descriptor.padding_and_bitset = 3;
  win.descriptor.vendor_specific = 0xff;
  win.descriptor.paralen = 0x14;
  win.avision.bitset1 = 0x61;
  win.avision.highlight = 0xff;
  set_double (win.avision.line_width, FOCUS_STRIDE);
  set_double (win.avision.line_count, FOCUS_LINES);
  set_double (win.avision.type.normal.r_exposure_time, 100);
  set_double (win.avision.type.normal.g_exposure_time, 100);
  set_double (win.avision.type.normal.b_exposure_time, 100);
  win.avision.type.normal.single_sheet_scan = 0x10;
  if (sweep) {
    win.avision.type.normal.bitset2 = 2;
    win.avision.type.normal.bitset3 = 8;
    win.avision.type.normal.auto_focus = 1;
  }
  return avision_cmd (&s->av_con, &cmd, sizeof (cmd), &win, length, NULL, NULL);
}

static SANE_Status
minolta_focus_run (Avision_Scanner *s, unsigned x, unsigned y, SANE_Int *position,
                  SANE_Bool *confident, void (*progress)(int, int))
{
  const uint8_t scan[] = { AVISION_SCSI_SCAN, 0, 0, 0, 1, 0x80 };
  struct command_read read_setup = { 0 };
  uint8_t setup[256], block[FOCUS_CHUNK_LINES * FOCUS_STRIDE];
  size_t size = sizeof (setup);
  unsigned best = 0, lowest = ~0u;
  int peak = FOCUS_RADIUS;
  SANE_Status status;

  status = minolta_set_focus (s, FOCUS_RADIUS);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_focus_window (s, x, y, SANE_FALSE);
  if (status != SANE_STATUS_GOOD) return status;
  if (s->hw->inquiry_3x3_matrix && s->hw->inquiry_asic_type >= AV_ASIC_C6) {
    status = send_3x3_matrix (s);
    if (status != SANE_STATUS_GOOD) return status;
  }
  /* A re-opened, loaded scanner can reach focus before its first image.
     Apply the same RGB lookup tables that the first normal scan installs. */
  if (!s->page && !disable_gamma_table && !(s->hw->hw->feature_type & AV_NO_GAMMA)) {
    const color_mode previous = s->c_mode;
    s->c_mode = AV_TRUECOLOR;
    status = send_gamma (s);
    s->c_mode = previous;
    if (status != SANE_STATUS_GOOD) return status;
  }
  status = reserve_unit (s);
  if (status != SANE_STATUS_GOOD) return status;
  status = avision_cmd (&s->av_con, scan, sizeof (scan), NULL, 0, NULL, NULL);
  if (status != SANE_STATUS_GOOD) return status;
  read_setup.opc = AVISION_SCSI_READ;
  read_setup.datatypecode = 0x10; /* setup scan preceding the optical sweep */
  set_double (read_setup.datatypequal, s->hw->data_dq);
  set_triple (read_setup.transferlen, sizeof (setup));
  status = avision_cmd (&s->av_con, &read_setup, sizeof (read_setup), NULL, 0, setup, &size);
  if (status != SANE_STATUS_GOOD) return status;
  if (size != sizeof (setup)) return SANE_STATUS_IO_ERROR;
  status = minolta_focus_window (s, x, y, SANE_TRUE);
  if (status != SANE_STATUS_GOOD) return status;
  status = avision_cmd (&s->av_con, scan, sizeof (scan), NULL, 0, NULL, NULL);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_ready (s);
  if (status != SANE_STATUS_GOOD) return status;
  status = send_acceleration_table (s);
  if (status != SANE_STATUS_GOOD) return status;

  for (int first = 0; first < FOCUS_LINES; first += FOCUS_CHUNK_LINES) {
    int lines = FOCUS_LINES - first;
    if (lines > FOCUS_CHUNK_LINES) lines = FOCUS_CHUNK_LINES;
    const size_t requested = (size_t)lines * FOCUS_STRIDE;
    size = requested;
    status = read_data (s, block, &size);
    if (status != SANE_STATUS_GOOD) return status;
    if (size != requested) return SANE_STATUS_IO_ERROR;
    /* The 344 wire rows include trailing padding. Position +170 is row 0. */
    for (int row = 0; row < lines && first + row < FOCUS_POSITIONS; ++row) {
      const uint8_t *pixels = block + row * FOCUS_STRIDE;
      unsigned score = 0;
      for (int i = 3; i < FOCUS_STRIDE; ++i)
        score += abs ((int)pixels[i] - (int)pixels[i-3]);
      if (score > best) {
        best = score;
        peak = first + row;
      }
      if (score < lowest) lowest = score;
    }
    if (progress) progress (first + lines, FOCUS_LINES);
  }
  status = release_unit (s, 0);
  if (status != SANE_STATUS_GOOD) return status;
  /* The vendor sequence re-establishes the lens origin before parking. */
  status = minolta_set_focus (s, 0);
  if (status != SANE_STATUS_GOOD) return status;
  status = object_position (s, AVISION_SCSI_OP_GO_HOME);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_ready (s);
  if (status != SANE_STATUS_GOOD) return status;
  /* Retain the launcher's low-detail fallback; a flat line has no focus peak. */
  *confident = best > FOCUS_STRIDE && best * 100 > lowest * 104;
  *position = *confident ? FOCUS_RADIUS - peak : 0;
  return SANE_STATUS_GOOD;
}

SANE_Status
sane_avision_minolta_autofocus (SANE_Handle handle, SANE_Int *position,
                                SANE_Bool *confident, void (*progress)(int, int))
{
  Avision_Scanner *s = first_handle;
  while (s && s != handle) s = s->next;
  if (!s || !position || !confident) return SANE_STATUS_INVAL;
  if (!is_minolta_5400 (s) || s->av_con.connection_type != AV_USB)
    return SANE_STATUS_UNSUPPORTED;
  if (s->transport_status != SANE_STATUS_GOOD) return s->transport_status;
  if (s->scanning || s->prepared || s->duplex_rear_valid) return SANE_STATUS_DEVICE_BUSY;
  const int frame = s->hw->current_frame, holder = s->hw->holder_type;
  if ((holder != 2 && holder != 3) || frame < 1 || frame > s->hw->frame_range.max)
    return SANE_STATUS_NO_DOCS;
  const double scale = FOCUS_DPI / 25.4;
  const int x = (int)((SANE_UNFIX(s->val[OPT_TL_X].w) + SANE_UNFIX(s->val[OPT_BR_X].w)) * scale / 2);
  const int y = (int)((SANE_UNFIX(s->val[OPT_TL_Y].w) + SANE_UNFIX(s->val[OPT_BR_Y].w)) * scale / 2);
  if (x < FOCUS_PIXELS / 2 || x + FOCUS_PIXELS / 2 > 5232 || y < 0 || y >= 7800)
    return SANE_STATUS_INVAL;

  s->av_con.focus_sweep = SANE_TRUE; /* never replay an ambiguous transfer */
  SANE_Status status = minolta_wait_for_frame (s, frame);
  if (status == SANE_STATUS_GOOD)
    status = minolta_focus_run (s, x - FOCUS_PIXELS / 2, y, position, confident, progress);
  if (status == SANE_STATUS_GOOD)
    status = minolta_wait_for_frame (s, frame);
  if (status == SANE_STATUS_GOOD && *confident)
    status = minolta_set_focus (s, *position);
  s->av_con.focus_sweep = SANE_FALSE;
  s->transport_status = status;
  return status;
}
