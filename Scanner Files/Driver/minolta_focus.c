/* Apply one absolute focus position to the selected FS-V4 frame. No firmware
   autofocus sweep is issued. Normal RGB spot captures measure sharpness. */
SANE_Status
sane_avision_minolta_set_frame_focus (SANE_Handle handle, SANE_Int frame, SANE_Int position)
{
  Avision_Scanner *s = first_handle;
  while (s && s != handle) s = s->next;
  if (!s || position < minolta_focus_range.min || position > minolta_focus_range.max)
    return SANE_STATUS_INVAL;
  if (!is_minolta_5400 (s) || s->av_con.connection_type != AV_USB)
    return SANE_STATUS_UNSUPPORTED;
  if (s->transport_status != SANE_STATUS_GOOD) return s->transport_status;
  if (s->scanning || s->prepared || s->duplex_rear_valid) return SANE_STATUS_DEVICE_BUSY;
  if ((s->hw->holder_type != 2 && s->hw->holder_type != 3) ||
      frame < 1 || frame > s->hw->frame_range.max)
    return SANE_STATUS_NO_DOCS;

  s->av_con.focus_sweep = SANE_TRUE; /* one submission per positioning command */
  SANE_Status status = minolta_wait_for_frame (s, frame);
  if (status == SANE_STATUS_GOOD)
    status = minolta_set_focus (s, position);
  s->av_con.focus_sweep = SANE_FALSE;
  s->transport_status = status;
  return status;
}
