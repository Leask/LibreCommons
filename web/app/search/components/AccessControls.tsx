export default function AccessControls({
  openApiKeyDialog,
  handleClearStoredKeys,
}: {
  openApiKeyDialog: () => void
  handleClearStoredKeys: () => void
}) {
  void openApiKeyDialog
  void handleClearStoredKeys

  // BYOK controls are intentionally hidden while queries are allowed without
  // a user-supplied model key. Keep this component as the restore point for
  // the previous BYOK UI.
  //
  // Previous UI:
  // <SidebarGroup className="mt-auto">
  //   <SidebarGroupLabel>Access</SidebarGroupLabel>
  //   <SidebarGroupContent>
  //     <SidebarMenu>
  //       <SidebarMenuItem>
  //         <SidebarMenuButton asChild>
  //           <button type="button" onClick={openApiKeyDialog}>
  //             <KeyRound />
  //             <span>Bring your own key</span>
  //           </button>
  //         </SidebarMenuButton>
  //       </SidebarMenuItem>
  //       <SidebarMenuItem>
  //         <SidebarMenuButton asChild>
  //           <button type="button" onClick={handleClearStoredKeys}>
  //             <Trash2 />
  //             <span>Clear stored keys</span>
  //           </button>
  //         </SidebarMenuButton>
  //       </SidebarMenuItem>
  //     </SidebarMenu>
  //   </SidebarGroupContent>
  // </SidebarGroup>
  return null
}
