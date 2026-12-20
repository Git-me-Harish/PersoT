permit(principal is Agent, action == Action::"accessTool", resource is Tool)
when { principal.grants.contains(resource) };
