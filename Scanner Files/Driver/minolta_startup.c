/* Native startup of the original USB Minolta FS-V4. Included by avision.c. */
static SANE_Status
minolta_reference_read (Avision_Scanner *s, uint8_t datatype, void *data, size_t length)
{
  struct command_read cmd = { 0 };
  size_t received = length;
  cmd.opc = AVISION_SCSI_READ;
  cmd.datatypecode = datatype;
  set_double (cmd.datatypequal, s->hw->data_dq);
  set_triple (cmd.transferlen, length);
  SANE_Status status = avision_cmd (&s->av_con, &cmd, sizeof cmd, NULL, 0, data, &received);
  if (status == SANE_STATUS_GOOD && received != length) return SANE_STATUS_IO_ERROR;
  return status;
}

static SANE_Status
minolta_reference_control (Avision_Scanner *s, uint8_t datatype)
{
  struct command_send cmd = { 0 };
  const uint8_t reset[8] = { 0 };
  cmd.opc = AVISION_SCSI_SEND;
  cmd.datatypecode = datatype;
  set_triple (cmd.transferlen, sizeof reset);
  SANE_Status status = avision_cmd (&s->av_con, &cmd, sizeof cmd, reset, sizeof reset, NULL, NULL);
  if (status != SANE_STATUS_GOOD) return status;
  return minolta_ready (s);
}

static SANE_Status
minolta_confirm_empty (Avision_Scanner *s)
{
  SANE_Status status = minolta_ready (s);
  if (status != SANE_STATUS_GOOD) return status;
  status = get_frame_info (s);
  if (status != SANE_STATUS_GOOD) return status;
  return s->hw->holder_type == 0xff ? SANE_STATUS_GOOD : SANE_STATUS_DEVICE_BUSY;
}

/* Full-width, one-line optical reference used by the FS-V4 at cold startup.
   The 72-byte device window includes the four 100% exposures and paired readout. */
static SANE_Status
minolta_measure_reference (Avision_Scanner *s)
{
  static const uint8_t window[72] = {
    0,0,0,0,0,0,0x0b,0x33, 0,0,0x15,0x18,0x15,0x18,0,0,
    0,0,0,0,0,0,0,0,0x14,0x70,0,0,0,1,0x80,0x80,
    0x80,5,12,0,0x7f,3,0,0,0,0,0,0,0,0,0,0,
    0xff,0x14,0x60,0xff,0,0x7a,0xa0,0,1,0,100,0,100,0,100,0,
    100,1,0,0,0,0,0x11,0
  };
  struct calibration_format format = { 0 };
  SANE_Status status = get_calib_format (s, &format);
  if (status != SANE_STATUS_GOOD) return status;
  if (format.flags == 2 || format.flags == 3) return SANE_STATUS_GOOD;
  if (format.flags != 1) return SANE_STATUS_UNSUPPORTED;

  /* Do not move the lens or start the dark acquisition with film installed. */
  status = minolta_confirm_empty (s);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_reference_control (s, AVISION_DATATYPECODE_MINOLTA_FOCUS);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_reference_control (s, 0x92);
  if (status != SANE_STATUS_GOOD) return status;

  uint8_t exposure_format[16], exposure[2770];
  status = wait_4_light (s);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_ready (s);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_reference_read (s, 0x70, exposure_format, sizeof exposure_format);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_ready (s);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_reference_read (s, 0x71, exposure, sizeof exposure);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_reference_control (s, 0x92);
  if (status != SANE_STATUS_GOOD) return status;

  struct command_set_window cmd = { 0 };
  cmd.opc = AVISION_SCSI_SET_WINDOW;
  set_triple (cmd.transferlen, sizeof window);
  status = avision_cmd (&s->av_con, &cmd, sizeof cmd, window, sizeof window, NULL, NULL);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_ready (s);
  if (status != SANE_STATUS_GOOD) return status;
  status = get_calib_format (s, &format);
  if (status != SANE_STATUS_GOOD) return status;
  if (format.flags == 2 || format.flags == 3) return SANE_STATUS_GOOD;
  if (format.flags != 1 || format.pixel_per_line != 5232 || format.bytes_per_channel != 2 ||
      format.channels != 3 || !format.lines || format.lines > 85)
    return SANE_STATUS_UNSUPPORTED;
  status = minolta_ready (s);
  if (status != SANE_STATUS_GOOD) return status;
  /* The paired RGB/IR window returns twice the RGB calibration byte count. */
  const size_t size = (size_t)format.pixel_per_line * 2 * format.channels * format.lines * 2;
  uint8_t *dark = malloc (size);
  if (!dark) return SANE_STATUS_NO_MEM;
  status = minolta_reference_read (s, 0x66, dark, size);
  if (status == SANE_STATUS_GOOD) {
    size_t i = 0;
    while (i < size && dark[i] == 0xff) ++i;
    if (i == size) status = SANE_STATUS_IO_ERROR;
  }
  free (dark);
  if (status != SANE_STATUS_GOOD) return status;
  /* Restore the SANE imaging window in the caller. It applies the device's
     requested shading correction there, using its own dark/white tables. */
  return minolta_confirm_empty (s);
}

static SANE_Status
minolta_firmware_query (Avision_Scanner *s, char revision[5], SANE_Int *requested)
{
  uint8_t info[AVISION_INQUIRY_SIZE_V1] = { 0 };
  firmware_status fw = { 0 };
  SANE_Status status = inquiry (s->av_con, info, sizeof info);
  if (status != SANE_STATUS_GOOD) return status;
  if (memcmp (info + 8, "MINOLTA FS-V4           ", 24)) return SANE_STATUS_UNSUPPORTED;
  memcpy (revision, info + 32, 4);
  revision[4] = 0;
  status = minolta_reference_read (s, AVISION_DATATYPECODE_FIRMWARE_STATUS, &fw, sizeof fw);
  if (status == SANE_STATUS_GOOD) *requested = fw.download_firmware;
  return status;
}

/* Model-specific OEM loader. Both 1.1.5 MFSBaseLib and the avis driver append
   a little-endian sum of the file bytes to a single type-90 SEND. */
SANE_Status
sane_avision_minolta_load_firmware (SANE_String_Const name, const uint8_t *payload, size_t size)
{
  const size_t image_size = 57165;
  Avision_Scanner probe = { 0 };
  Avision_Device *dev;
  char revision[5];
  SANE_Int requested = 0;
  if (!name || !payload || size != image_size + 4 ||
      memcmp (payload + 53519, "MINOLTA FS-V4           1.10", 28)) return SANE_STATUS_INVAL;
  uint32_t sum = 0;
  for (size_t i = 0; i < image_size; ++i) sum += payload[i];
  if (sum != 5961230 || payload[image_size] != (uint8_t)sum ||
      payload[image_size+1] != (uint8_t)(sum >> 8) ||
      payload[image_size+2] != (uint8_t)(sum >> 16) || payload[image_size+3] != 0)
    return SANE_STATUS_INVAL;
  for (dev = first_dev; dev; dev = dev->next)
    if (!strcmp (name, dev->sane.name)) break;
  if (!dev) return SANE_STATUS_INVAL;
  probe.hw = dev;
  probe.av_con = dev->connection;
  if (!is_minolta_5400 (&probe) || probe.av_con.connection_type != AV_USB)
    return SANE_STATUS_UNSUPPORTED;
  SANE_Status status = avision_open (name, &probe.av_con, sense_handler, NULL);
  if (status != SANE_STATUS_GOOD) return status;
  status = minolta_ready (&probe);
  if (status != SANE_STATUS_GOOD) goto done;
  status = minolta_firmware_query (&probe, revision, &requested);
  if (status != SANE_STATUS_GOOD || !requested || !strcmp (revision, "1.10")) goto done;
  if (requested != 1 || strcmp (revision, "1.07")) { status = SANE_STATUS_UNSUPPORTED; goto done; }
  status = minolta_sense_holder (&probe);
  if (status != SANE_STATUS_GOOD) goto done;
  if (dev->holder_type != 0xff) { status = SANE_STATUS_DEVICE_BUSY; goto done; }
  struct command_send cmd = { 0 };
  cmd.opc = AVISION_SCSI_SEND;
  cmd.datatypecode = AVISION_DATATYPECODE_FIRMWARE_STATUS;
  set_triple (cmd.transferlen, size);
  status = avision_cmd (&probe.av_con, &cmd, sizeof cmd, payload, size, NULL, NULL);
  if (status != SANE_STATUS_GOOD) goto done;
  usleep (3000000);
  status = minolta_ready (&probe);
  if (status != SANE_STATUS_GOOD) goto done;
  status = minolta_firmware_query (&probe, revision, &requested);
  if (status == SANE_STATUS_GOOD && strcmp (revision, "1.10")) status = SANE_STATUS_IO_ERROR;
done:
  avision_close (&probe.av_con);
  return status;
}
