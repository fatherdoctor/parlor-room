// The delivery chip under one of the operator's messages (room design, section 6.4). It draws nothing yet.
//
// DeliveryChip({ item, receipts, members, onShow })
//   item       the message
//   receipts   its value in the `receipts` key: one record for each member ID, or undefined
//   members    the roster of the snapshot
//   onShow     onShow(seq) brings the message with that number into view
// It draws `ul.receipts` with one `li.receipt[data-word]` (`.sign`, `.word`) for each member.
export function DeliveryChip() {
  return null;
}
