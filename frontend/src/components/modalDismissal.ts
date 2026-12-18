/** 保存操作进行时统一禁用遮罩、关闭按钮和键盘退出。可取消的上传仍由业务弹窗处理。 */
export function modalDismissal(busy: boolean) {
  return {
    mask: { closable: !busy },
    keyboard: !busy,
    closable: !busy,
    cancelButtonProps: { disabled: busy },
  };
}
